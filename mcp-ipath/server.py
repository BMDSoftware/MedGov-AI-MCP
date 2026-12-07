#!/usr/bin/env python3
"""
MCP iPath Server - Tools for fetching ROIs from whole-slide images via the iPath DICOM server.

Provides four atomic tools:
  - fetch_thumbnail: Download a scaled overview of the whole slide to a local file
  - get_slide_dimensions: Retrieve full slide pixel dimensions from Dicoogle /dump
  - scale_roi_to_slide: Scale thumbnail-space bounding box to slide-space coordinates
  - fetch_roi: Fetch a high-res ROI (width/height hard-clamped to 2700px)

No vision model is run here. Visual reasoning is done by the LLM agent.
"""

import sys
from typing import Annotated, Any, Dict

import httpx
from pydantic import Field
from pathlib import Path
from mcp.server.fastmcp import FastMCP


IPATH_BASE = "https://ipath.bmd-software.com/dicoogle"
DICOMWEB_BASE = "https://ipath.bmd-software.com/dicoogle/ext/dicom-web"
WSI_BASE = "https://ipath.bmd-software.com/dicoogle/wsi"
MAX_ROI_DIM = 2700
UID_SUFFIX = ".1.1.1.1.1.1.1"


def normalize_uid(uid: str) -> str:
    """Append the standard iPath UID suffix if not already present."""
    uid = uid.strip()
    if not uid.endswith(UID_SUFFIX):
        uid += UID_SUFFIX
    return uid


def _validate_uid(uid: str) -> bool:
    """Return True if uid is a valid DICOM UID (digits and dots only, max 64 chars)."""
    uid = uid.strip()
    if not uid or len(uid) > 64:
        return False
    return all(c.isdigit() or c == "." for c in uid)


def log(msg: str):
    """Log to stderr to avoid interfering with stdio JSON-RPC protocol."""
    print(msg, file=sys.stderr, flush=True)


def _pyramid_levels(slide_uid: str) -> list:
    """Pyramid levels of a slide, largest first: [{"uid", "width", "height"}, ...].

    Slides differ in their number of levels and in the size of the smallest one,
    so the levels are read from iPath: the slide's series from Dicoogle /dump,
    then every level of that series from /wsi/pinfo.
    """
    with httpx.Client(timeout=30) as client:
        r = client.get(f"{IPATH_BASE}/dump", params={"uid": slide_uid})
        r.raise_for_status()
        series_uid = r.json().get("results", {}).get("fields", {}).get("SeriesInstanceUID")
        if not series_uid:
            raise ValueError(f"slide not found in iPath: {slide_uid}")
        r = client.get(f"{WSI_BASE}/pinfo", params={"SeriesInstanceUID": series_uid})
        r.raise_for_status()
    data = r.json()
    levels = [data] + data.get("subresolution_images", [])
    return [{"uid": lv["SOPInstanceUID"], "width": int(lv["width"]), "height": int(lv["height"])} for lv in levels]


mcp = FastMCP("ipath")


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool()
def fetch_thumbnail(
    slide_uid: Annotated[str, Field(description="DICOM UID of the slide (e.g. 2.25.338...)")],
    output_path: Annotated[str, Field(description="Absolute path where the image will be saved")],
    width: Annotated[int, Field(description="Maximum thumbnail width in pixels (default 844)")] = 844,
    height: Annotated[int, Field(description="Maximum thumbnail height in pixels (default 588)")] = 588,
) -> Dict[str, Any]:
    """Download a scaled overview of a whole-slide iPath image to a local file. Returns width/height to use as thumb_img_w/thumb_img_h in scale_roi_to_slide."""
    slide_uid = slide_uid.strip()
    try:
        levels = _pyramid_levels(slide_uid)
        # Largest pyramid level within width x height; the smallest level if none fits.
        fitting = [lv for lv in levels if lv["width"] <= width and lv["height"] <= height]
        level = fitting[0] if fitting else levels[-1]
        if level["width"] > MAX_ROI_DIM or level["height"] > MAX_ROI_DIM:
            return {"success": False, "error": f"smallest pyramid level is larger than {MAX_ROI_DIM}px"}
        # The whole level, so the image covers the whole slide.
        url = f"{IPATH_BASE}/roi?x=0&y=0&width={level['width']}&height={level['height']}&uid={level['uid']}"
        log(f"fetch_thumbnail: {url}")
        with httpx.Client(timeout=30) as client:
            r = client.get(url)
            r.raise_for_status()
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(r.content)
        return {"success": True, "path": output_path, "width": level["width"], "height": level["height"], "image_for_llm": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


@mcp.tool()
def get_slide_dimensions(
    slide_uid: Annotated[str, Field(description="DICOM UID of the slide")],
) -> Dict[str, Any]:
    """Get the full pixel dimensions of a whole-slide iPath image."""
    slide_uid = slide_uid.strip()
    url = f"{IPATH_BASE}/dump?uid={slide_uid}"
    log(f"get_slide_dimensions: {url}")
    try:
        with httpx.Client(timeout=15) as client:
            r = client.get(url)
            r.raise_for_status()
        data = r.json()
        fields = data.get("results", {}).get("fields", {})
        width = fields.get("TotalPixelMatrixColumns")
        height = fields.get("TotalPixelMatrixRows")
        if width is None or height is None:
            return {
                "success": False,
                "error": "TotalPixelMatrix fields not found",
                "fields": list(fields.keys()),
            }
        return {"success": True, "width": int(width), "height": int(height)}
    except Exception as e:
        return {"success": False, "error": str(e)}


@mcp.tool()
def scale_roi_to_slide(
    thumb_x: Annotated[float, Field(description="Left edge of the bounding box in thumbnail pixels")],
    thumb_y: Annotated[float, Field(description="Top edge of the bounding box in thumbnail pixels")],
    thumb_w: Annotated[float, Field(description="Width of the bounding box in thumbnail pixels. HARD LIMIT: MUST NOT exceed 30. If your visual estimate is larger, clamp it to 30.")],
    thumb_h: Annotated[float, Field(description="Height of the bounding box in thumbnail pixels. HARD LIMIT: MUST NOT exceed 30. If your visual estimate is larger, clamp it to 30.")],
    thumb_img_w: Annotated[float, Field(description="Thumbnail image width in pixels (returned by fetch_thumbnail)")],
    thumb_img_h: Annotated[float, Field(description="Thumbnail image height in pixels (returned by fetch_thumbnail)")],
    slide_w: Annotated[int, Field(description="Full slide width in pixels (returned by get_slide_dimensions)")],
    slide_h: Annotated[int, Field(description="Full slide height in pixels (returned by get_slide_dimensions)")],
) -> Dict[str, Any]:
    """Scale a bounding box from thumbnail coordinates to full slide coordinates."""
    scale_x = slide_w / thumb_img_w
    scale_y = slide_h / thumb_img_h

    cx = round((thumb_x + thumb_w / 2) * scale_x)
    cy = round((thumb_y + thumb_h / 2) * scale_y)

    w = min(round(thumb_w * scale_x), MAX_ROI_DIM)
    h = min(round(thumb_h * scale_y), MAX_ROI_DIM)

    x = max(0, min(cx - w // 2, slide_w - w))
    y = max(0, min(cy - h // 2, slide_h - h))

    return {"x": x, "y": y, "width": w, "height": h}


@mcp.tool()
def fetch_roi(
    slide_uid: Annotated[str, Field(description="DICOM UID of the slide")],
    x: Annotated[int, Field(description="Left edge of the ROI in full slide pixels")],
    y: Annotated[int, Field(description="Top edge of the ROI in full slide pixels")],
    width: Annotated[int, Field(description="Width of the ROI in full slide pixels (max 2700)")],
    height: Annotated[int, Field(description="Height of the ROI in full slide pixels (max 2700)")],
    output_path: Annotated[str, Field(description="Absolute path where the image will be saved")],
) -> Dict[str, Any]:
    """Fetch a high-res ROI from a whole-slide iPath image. Width/height clamped to 2700px. Workflow: fetch_thumbnail -> identify bbox -> get_slide_dimensions -> scale_roi_to_slide -> fetch_roi."""
    slide_uid = slide_uid.strip()
    clamped = width > MAX_ROI_DIM or height > MAX_ROI_DIM
    width = min(width, MAX_ROI_DIM)
    height = min(height, MAX_ROI_DIM)

    url = f"{IPATH_BASE}/roi?x={x}&y={y}&width={width}&height={height}&uid={slide_uid}"
    log(f"fetch_roi: {url} (clamped={clamped})")
    try:
        with httpx.Client(timeout=60) as client:
            r = client.get(url)
            r.raise_for_status()
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(r.content)
        return {
            "success": True,
            "path": output_path,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "clamped": clamped,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


@mcp.tool()
def get_series_instances(
    series_uid: Annotated[str, Field(description="Series Instance UID to query (digits and dots only)")],
) -> Dict[str, Any]:
    """List all pyramid-level instances in a WSI series with their SOP Instance UIDs and pixel dimensions. The response includes a 'smallest' field with the lowest-resolution instance. Only call fetch_dicom_instance if you need the actual file content."""
    series_uid = normalize_uid(series_uid)
    if not _validate_uid(series_uid):
        return {"success": False, "error": "invalid arguments"}

    url = f"{WSI_BASE}/pinfo"
    log(f"get_series_instances: {url}?SeriesInstanceUID={series_uid}")
    try:
        with httpx.Client(timeout=15) as client:
            r = client.get(url, params={"SeriesInstanceUID": series_uid})
            r.raise_for_status()
        data = r.json()

        # Build flat list: top-level entry first, then subresolutions (already ordered large->small)
        instances = [
            {
                "sop_instance_uid": data["SOPInstanceUID"],
                "width": data["width"],
                "height": data["height"],
                "ntiles": data.get("ntiles"),
                "level": 0,
            }
        ]
        for i, sub in enumerate(data.get("subresolution_images", []), start=1):
            instances.append(
                {
                    "sop_instance_uid": sub["SOPInstanceUID"],
                    "width": sub["width"],
                    "height": sub["height"],
                    "ntiles": sub.get("ntiles"),
                    "level": i,
                }
            )

        smallest = instances[-1] if instances else None
        return {"success": True, "instances": instances, "smallest": smallest}
    except Exception as e:
        return {"success": False, "error": str(e)}


@mcp.tool()
def fetch_dicom_instance(
    study_uid: Annotated[str, Field(description="Study Instance UID (digits and dots only)")],
    series_uid: Annotated[str, Field(description="Series Instance UID (digits and dots only)")],
    instance_uid: Annotated[str, Field(description="SOP Instance UID (digits and dots only)")],
    output_path: Annotated[str, Field(description="Absolute path where the .dcm file will be saved")],
) -> Dict[str, Any]:
    """Download a DICOM instance file from the DICOMweb server. Only call this when you need the actual file content — use get_series_instances to discover instance UIDs and dimensions without downloading."""
    for name, uid in [("study_uid", study_uid), ("series_uid", series_uid), ("instance_uid", instance_uid)]:
        if not _validate_uid(uid):
            return {"success": False, "error": f"invalid arguments: {name}"}

    url = f"{DICOMWEB_BASE}/studies/{study_uid.strip()}/series/{series_uid.strip()}/instances/{instance_uid.strip()}"
    log(f"fetch_dicom_instance: {url}")
    try:
        with httpx.Client(timeout=60, follow_redirects=True) as client:
            r = client.get(url, headers={"Accept": "application/dicom"})
            r.raise_for_status()
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(r.content)
        return {
            "success": True,
            "path": output_path,
            "size_bytes": len(r.content),
            "study_uid": study_uid.strip(),
            "series_uid": series_uid.strip(),
            "instance_uid": instance_uid.strip(),
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


if __name__ == "__main__":
    log("Starting iPath MCP server...")
    mcp.run(transport="stdio")
