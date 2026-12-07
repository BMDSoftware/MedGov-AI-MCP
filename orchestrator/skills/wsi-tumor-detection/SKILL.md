---
name: wsi-tumor-detection
description: Use this skill when the user wants to find tumors or suspicious regions in any organ image or tissue sample identified by a UID, slide ID, or accession number — and wants tumor detection, localization, or a pathology report. Covers the full workflow: visual inspection of the slide, zooming into the most suspicious region, cell counting, and report generation.
---

# Whole-Slide Image (WSI) Tumor Detection Workflow (iPath)

**Goal:** Given a slide UID, locate the most suspicious region visually and retrieve a high-resolution view of it for cell-level analysis.

The agent acts as the vision model — there is no AI detection tool. Visual inspection happens after thumbnail and ROI images are fetched. This workflow applies to any whole-slide pathology image regardless of tissue type or organ.

## Tools and Sequence

1. **Fetch the whole-slide thumbnail**
   - `ipath.fetch_thumbnail(slide_uid, output_path, width=844, height=588)`
   - The result includes `image_for_llm: true` — the agent can see this image directly
   - Save the returned `width` and `height` (actual values, needed in step 4)

2. **Visual inspection** *(no tool call)*
   - Examine the thumbnail and identify the **single most probable tumor location** — the region with the highest suspicion based on color, texture, and structural abnormality
   - You must commit to one bounding box before continuing. If multiple regions are suspicious, note them all but select only the most prominent for the ROI fetch
   - Estimate a bounding box in thumbnail pixel coordinates: `(thumb_x, thumb_y, thumb_w, thumb_h)`
   - **HARD LIMIT: `thumb_w` MUST NOT exceed 30 and `thumb_h` MUST NOT exceed 30. If your visual estimate is larger, clamp it to 30. Never pass a value above 30 for width or height in step 4.**
   - Describe the finding to the clinician before continuing

3. **Get full slide dimensions**
   - `ipath.get_slide_dimensions(slide_uid)`

4. **Scale the bounding box to full-slide coordinates**
   - `ipath.scale_roi_to_slide(thumb_x, thumb_y, thumb_w, thumb_h, thumb_img_w, thumb_img_h, slide_w, slide_h)`
   - Use the actual `width`/`height` returned in step 1 as `thumb_img_w`/`thumb_img_h`

5. **Fetch the high-resolution ROI**
   - `ipath.fetch_roi(slide_uid, x, y, width, height, output_path)`
   - The server clamps dimensions to 2700px max per side

6. **Count cells in the ROI**
   - Call `cellpose.segment_cells_2d(image_path=<roi_output_path>, model_type="cpsam")`
   - The result includes `output_path` (the mask file) and `cell_count` — the number of detected cells (`masks.max()`)
   - Report the cell count to the clinician as part of the findings

7. **Generate a pathology report**
   - Read the pathology report template `clinical-reports/assets/pathology_report_template.md` (inside the skills directory) and use its structure
   - Fill the report with the results obtained in the previous steps
   - Fill a field only with a value from the results of the previous steps. Write "Not assessed: requires review by a pathologist" in every field without such a value, including any description of the tissue or the cells and the diagnosis; do not infer them from the slide image.
   - Do not fill any signature field (pathologist, certification, license, electronic signature date, examined by). Replace the whole Signature section with: "Not signed: AI-generated preliminary report, not reviewed by a pathologist"
   - Write the report in Markdown and save it as a `.md` file with `utils.write_file(path=..., content=...)`

## Key Notes

- The slide UID (DICOM SOPInstanceUID) must come from the user. Ask for it if not provided.
- In chat messages, describe findings in clinical language only, with no file paths or tool names.
