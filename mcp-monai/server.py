#!/usr/bin/env python3
"""
MONAI MCP Server with Real Inference
Provides medical image analysis using MONAI pre-trained models
"""

import os
import sys
import torch
import numpy as np
import monai
from typing import Annotated, Dict, Any, List, Optional
from pydantic import Field
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from monai.transforms import (
    LoadImage, EnsureChannelFirst, ScaleIntensity, ScaleIntensityRange, Compose,
    Spacing, Orientation, Resize, EnsureType, NormalizeIntensity, ThresholdIntensity,
    CenterScaleCrop, KeepLargestConnectedComponent, Lambda
)
from monai.data import PILReader
from monai.bundle import download, ConfigParser
from monai.networks.nets import UNet
from monai.inferers import sliding_window_inference


def log(msg: str):
    """Log to stderr to avoid interfering with stdio JSON-RPC protocol"""
    print(msg, file=sys.stderr, flush=True)

mcp = FastMCP("MONAI")

BUNDLE_ROOT = Path(__file__).parent / "bundles"
BUNDLE_ROOT.mkdir(exist_ok=True)

# Cache for loaded models
_model_cache = {}


def _resolve_model_name(name: str) -> str:
    """Resolve a potentially abbreviated or differently-cased model name to the
    canonical registry key. Falls back to the original name if no match found."""
    if name in MODEL_REGISTRY:
        return name
    lower = name.lower().replace("-", "_").replace(" ", "_")
    # 1. Case-insensitive exact match
    for key in MODEL_REGISTRY:
        if key.lower() == lower:
            return key
    # 2. Registry key starts with input (e.g. "wholebody_ct" -> "wholeBody_ct_segmentation")
    for key in MODEL_REGISTRY:
        if key.lower().startswith(lower):
            return key
    # 3. Input starts with registry key prefix (substring containment)
    for key in MODEL_REGISTRY:
        if lower in key.lower() or key.lower().replace("_", "") in lower.replace("_", ""):
            return key
    return name


# Available models from MONAI Model Zoo
MODEL_REGISTRY = {
    "spleen_ct_segmentation": {
        "category": "segmentation",
        "modality": "CT",
        "body_part": "abdomen",
        "description": "Spleen segmentation on CT - good for testing",
        "bundle_name": "spleen_ct_segmentation",
        "labels": {1: "spleen"},
        "input_size": [96, 96, 96],
        "num_classes": 2,
        "sw_batch_size": 1,
        "overlap": 0.5,
        # preprocessing from the bundle's configs/inference.json
        "pixdim": (1.5, 1.5, 2.0),
        "intensity": {"type": "range", "a_min": -57, "a_max": 164},
    },
    # swin_unetr_btcv_segmentation is disabled — the bundle uses an 'img_size'
    # constructor argument that SwinUNETR no longer accepts in current MONAI,
    # causing TypeError on model load. The LLM tends to prefer it over
    # spleen_ct_segmentation for abdominal CT because it lists 13 organs, but it
    # always fails. Re-enable once the bundle or MONAI version is updated.
    # "swin_unetr_btcv_segmentation": {
    #     "category": "segmentation",
    #     "modality": "CT",
    #     "body_part": "abdomen",
    #     "description": "Multi-organ segmentation (13 organs) on CT",
    #     "bundle_name": "swin_unetr_btcv_segmentation",
    #     "labels": {
    #         1: "spleen", 2: "right_kidney", 3: "left_kidney", 4: "gallbladder",
    #         5: "esophagus", 6: "liver", 7: "stomach", 8: "aorta",
    #         9: "inferior_vena_cava", 10: "portal_vein_and_splenic_vein",
    #         11: "pancreas", 12: "right_adrenal_gland", 13: "left_adrenal_gland"
    #     },
    #     "input_size": [96, 96, 96],
    #     "num_classes": 14,
    #     "sw_batch_size": 1,
    #     "overlap": 0.5,
    # },
    "pancreas_ct_dints_segmentation": {
        "category": "segmentation",
        "modality": "CT",
        "body_part": "abdomen",
        "description": "Pancreas and tumor segmentation on CT",
        "bundle_name": "pancreas_ct_dints_segmentation",
        "labels": {1: "pancreas", 2: "tumor"},
        "input_size": [96, 96, 96],
        "num_classes": 3,
        "sw_batch_size": 2,
        "overlap": 0.625,  # bundle's inferer value
        # preprocessing from the bundle's configs/inference.yaml
        "pixdim": (1.0, 1.0, 1.0),
        "intensity": {"type": "range", "a_min": -87, "a_max": 199},
    },
    "lung_nodule_ct_detection": {
        "category": "detection",
        "modality": "CT",
        "body_part": "chest",
        "description": "Lung nodule detection on CT",
        "bundle_name": "lung_nodule_ct_detection",
        "labels": {1: "nodule"},
        "input_size": [96, 96, 96],
        "num_classes": 2,
        "sw_batch_size": 4,
        "overlap": 0.5,
    },
    "brats_mri_segmentation": {
        "category": "segmentation",
        "modality": "MRI",
        "body_part": "head",
        "description": "Brain tumor segmentation on MRI - requires one 4-channel volume in the order T1c, T1, T2, FLAIR (1 mm)",
        "bundle_name": "brats_mri_segmentation",
        "labels": {1: "necrotic_core", 2: "edema", 3: "enhancing_tumor"},
        # settings from the bundle's configs/inference.json (v0.5.4)
        "input_size": [240, 240, 160],
        "num_classes": 4,
        "sw_batch_size": 1,
        "overlap": 0.5,
        "pixdim": (1.0, 1.0, 1.0),  # bundle expects 1 mm input and doesn't resample
        "intensity": {"type": "normalize_channelwise"},
        # bundle output = 3 sigmoid channels (tumour core, whole tumour, enhancing tumour), combined
        # into one label map the way the bundle's postprocessing does
        "output_activation": "brats_regions",
    },
    "wholeBody_ct_segmentation": {
        "category": "segmentation",
        "modality": "CT",
        "body_part": "whole_body",
        "description": "Whole body CT segmentation (104 structures including head/neck)",
        "bundle_name": "wholeBody_ct_segmentation",
        "labels": {
            1: "spleen", 2: "kidney_right", 3: "kidney_left", 4: "gallbladder",
            5: "liver", 6: "stomach", 7: "aorta", 8: "inferior_vena_cava",
            9: "portal_vein_and_splenic_vein", 10: "pancreas",
            11: "adrenal_gland_right", 12: "adrenal_gland_left",
            13: "lung_upper_lobe_left", 14: "lung_lower_lobe_left",
            15: "lung_upper_lobe_right", 16: "lung_middle_lobe_right",
            17: "lung_lower_lobe_right",
            18: "vertebrae_L5", 19: "vertebrae_L4", 20: "vertebrae_L3",
            21: "vertebrae_L2", 22: "vertebrae_L1", 23: "vertebrae_T12",
            24: "vertebrae_T11", 25: "vertebrae_T10", 26: "vertebrae_T9",
            27: "vertebrae_T8", 28: "vertebrae_T7", 29: "vertebrae_T6",
            30: "vertebrae_T5", 31: "vertebrae_T4", 32: "vertebrae_T3",
            33: "vertebrae_T2", 34: "vertebrae_T1", 35: "vertebrae_C7",
            36: "vertebrae_C6", 37: "vertebrae_C5", 38: "vertebrae_C4",
            39: "vertebrae_C3", 40: "vertebrae_C2", 41: "vertebrae_C1",
            42: "esophagus", 43: "trachea",
            44: "heart_myocardium", 45: "heart_atrium_left",
            46: "heart_ventricle_left", 47: "heart_atrium_right",
            48: "heart_ventricle_right", 49: "pulmonary_artery",
            50: "brain",
            51: "iliac_artery_left", 52: "iliac_artery_right",
            53: "iliac_vena_left", 54: "iliac_vena_right",
            55: "small_bowel", 56: "duodenum", 57: "colon",
            58: "rib_left_1", 59: "rib_left_2", 60: "rib_left_3",
            61: "rib_left_4", 62: "rib_left_5", 63: "rib_left_6",
            64: "rib_left_7", 65: "rib_left_8", 66: "rib_left_9",
            67: "rib_left_10", 68: "rib_left_11", 69: "rib_left_12",
            70: "rib_right_1", 71: "rib_right_2", 72: "rib_right_3",
            73: "rib_right_4", 74: "rib_right_5", 75: "rib_right_6",
            76: "rib_right_7", 77: "rib_right_8", 78: "rib_right_9",
            79: "rib_right_10", 80: "rib_right_11", 81: "rib_right_12",
            82: "humerus_left", 83: "humerus_right",
            84: "scapula_left", 85: "scapula_right",
            86: "clavicula_left", 87: "clavicula_right",
            88: "femur_left", 89: "femur_right",
            90: "hip_left", 91: "hip_right", 92: "sacrum", 93: "face",
            94: "gluteus_maximus_left", 95: "gluteus_maximus_right",
            96: "gluteus_medius_left", 97: "gluteus_medius_right",
            98: "gluteus_minimus_left", 99: "gluteus_minimus_right",
            100: "autochthon_left", 101: "autochthon_right",
            102: "iliopsoas_left", 103: "iliopsoas_right",
            104: "urinary_bladder",
        },
        "input_size": [96, 96, 96],
        "num_classes": 105,
        "sw_batch_size": 1,
        "overlap": 0.25,
        "sw_mode": "gaussian",  # bundle's inferer blends windows this way
        "sw_padding_mode": "replicate",
        # preprocessing from the bundle's configs/inference.json
        "pixdim": (1.5, 1.5, 1.5),
        "intensity": {"type": "normalize"},
        # low-res model shipped with the bundle, used only if the high-res run won't fit in memory
        "lowres": {"pixdim": (3.0, 3.0, 3.0), "weights": "model_lowres.pt"},
    },
    "renalStructures_UNEST_segmentation": {
        "category": "segmentation",
        "modality": "CT",
        "body_part": "abdomen",
        "description": "Kidney and renal structure segmentation on CT (UNEsT architecture)",
        "bundle_name": "renalStructures_UNEST_segmentation",
        "labels": {1: "right_kidney", 2: "left_kidney", 3: "right_renal_cortex",
                   4: "left_renal_cortex", 5: "right_renal_medulla", 6: "left_renal_medulla"},
        "input_size": [96, 96, 96],
        "num_classes": 7,
        "sw_batch_size": 2,
        "overlap": 0.5,
    },
    "prostate_mri_anatomy": {
        "category": "segmentation",
        "modality": "MRI",
        "body_part": "pelvis",
        "description": "Prostate zonal segmentation (central gland, peripheral zone) on T2-weighted MRI",
        "bundle_name": "prostate_mri_anatomy",
        "labels": {1: "central_gland", 2: "peripheral_zone"},
        "input_size": [96, 96, 96],
        "num_classes": 3,
        "sw_batch_size": 4,
        "overlap": 0.5,
        # preprocessing from the bundle's configs/inference.json + docs (prostate158 center crop)
        "pixdim": (0.5, 0.5, 0.5),
        "intensity": {"type": "scale_normalize"},
        "use_channel": 0,          # multi-channel input (e.g. T2 + ADC): T2 is channel 0
        "center_crop_xy": 0.2,     # bundle's scripts/center_crop.py: 20% margin cut on each axial side
        "keep_largest": [1, 2],    # bundle postprocessing: KeepLargestConnectedComponent
    },
}

# File extension to modality hints
EXTENSION_HINTS = {
    ".dcm": {"format": "DICOM", "likely_3d": True},
    ".nii": {"format": "NIfTI", "likely_3d": True},
    ".nii.gz": {"format": "NIfTI (compressed)", "likely_3d": True},
    ".mha": {"format": "MetaImage", "likely_3d": True},
    ".mhd": {"format": "MetaImage", "likely_3d": True},
    ".nrrd": {"format": "NRRD", "likely_3d": True},
    ".png": {"format": "PNG", "likely_3d": False},
    ".jpg": {"format": "JPEG", "likely_3d": False},
    ".jpeg": {"format": "JPEG", "likely_3d": False},
}


def detect_modality_from_metadata(image_array: np.ndarray, path: str, is_dir: bool = False) -> Dict[str, Any]:
    """Detect image modality and characteristics from the image itself."""
    shape = image_array.shape
    is_3d = len(shape) >= 3 and (shape[0] > 4 if len(shape) == 3 else True)

    min_val = float(image_array.min())
    max_val = float(image_array.max())
    mean_val = float(image_array.mean())

    modality_hints = []

    # Hounsfield units range suggests CT (-1000 to +3000 typical)
    if min_val < -500 and max_val > 200:
        modality_hints.append("CT")
    # MRI typically has positive values with moderate-to-high dynamic range
    elif min_val >= 0 and max_val > 100:
        modality_hints.append("MRI")
    # X-ray/radiograph typically 2D with moderate range
    elif not is_3d and min_val >= 0:
        modality_hints.append("X-ray")

    ext = Path(path).suffix.lower()
    if path.endswith('.nii.gz'):
        ext = '.nii.gz'

    if is_dir:
        format_info = {"format": "DICOM series", "likely_3d": True}
    else:
        format_info = EXTENSION_HINTS.get(ext, {"format": "unknown", "likely_3d": None})

    return {
        "detected_modalities": modality_hints if modality_hints else ["unknown"],
        "is_3d": is_3d,
        "dimensions": len(shape),
        "file_format": format_info["format"],
        "intensity_range": {"min": min_val, "max": max_val, "mean": mean_val}
    }


def get_recommended_models(modality: str, body_part: Optional[str] = None) -> List[Dict]:
    """Get recommended models based on modality and body part."""
    recommended = []
    for name, info in MODEL_REGISTRY.items():
        if info["modality"].lower() == modality.lower():
            if body_part is None or info["body_part"].lower() == body_part.lower():
                recommended.append({
                    "name": name,
                    "description": info["description"],
                    "category": info["category"],
                    "body_part": info["body_part"]
                })
    return recommended


def load_model_from_bundle(bundle_path: Path, model_name: str, device: torch.device,
                           weights_file: Optional[str] = None) -> torch.nn.Module:
    """Load a model from a MONAI bundle. weights_file picks a specific file in models/ (e.g. model_lowres.pt)."""
    global _model_cache

    cache_key = f"{model_name}_{device}_{weights_file or 'default'}"
    if cache_key in _model_cache:
        return _model_cache[cache_key]

    # Try to find the model weights
    model_path = bundle_path / "models" / (weights_file or "model.pt")
    if weights_file and not model_path.exists():
        raise FileNotFoundError(f"{weights_file} not found in {bundle_path / 'models'}")
    if not model_path.exists():
        model_path = bundle_path / "models" / "model.ts"
    if not model_path.exists():
        # Try to find any .pt file
        pt_files = list((bundle_path / "models").glob("*.pt"))
        if pt_files:
            model_path = pt_files[0]

    if not model_path.exists():
        raise FileNotFoundError(f"No model weights found in {bundle_path / 'models'}")

    # Load inference config to get model architecture
    config_path = bundle_path / "configs" / "inference.json"
    if not config_path.exists():
        config_path = bundle_path / "configs" / "inference.yaml"

    model_info = MODEL_REGISTRY.get(model_name, {})
    num_classes = model_info.get("num_classes", 2)

    # Try to load using ConfigParser first
    try:
        parser = ConfigParser()
        parser.read_config(str(config_path))

        # Override bundle_root to the actual path (configs default to ".")
        parser["bundle_root"] = str(bundle_path)

        # Override device to use our detected device (configs may hardcode cuda)
        parser["device"] = device

        # Override nested device refs that may hardcode cuda (e.g. DiNTS dints_space)
        if "dints_space" in parser and isinstance(parser["dints_space"], dict):
            parser["dints_space"]["device"] = device

        # Override arch_ckpt loading device if present (DiNTS bundles)
        if "arch_ckpt_path" in parser:
            arch_path = str(bundle_path / "models" / "search_code_18590.pt")
            if os.path.exists(arch_path):
                parser["arch_ckpt"] = torch.load(arch_path, map_location=device, weights_only=False)

        # Get network from config
        if "network_def" in parser:
            model = parser.get_parsed_content("network_def")
        elif "network" in parser:
            model = parser.get_parsed_content("network")
        else:
            raise KeyError("No network definition found in config")

        # Load weights
        checkpoint = torch.load(str(model_path), map_location=device, weights_only=False)
        if isinstance(checkpoint, dict) and "state_dict" in checkpoint:
            model.load_state_dict(checkpoint["state_dict"])
        elif isinstance(checkpoint, dict) and "model" in checkpoint:
            model.load_state_dict(checkpoint["model"])
        else:
            model.load_state_dict(checkpoint)

        log(f"Model loaded via ConfigParser: {type(model).__name__}")

    except Exception as e:
        log(f"ConfigParser failed: {e}, trying fallback...")

        # Fallback 1: TorchScript model
        ts_path = bundle_path / "models" / "model.ts"
        if ts_path.exists():
            log(f"Loading TorchScript model from {ts_path}")
            model = torch.jit.load(str(ts_path), map_location=device)
        else:
            # Fallback 2: Create UNet (only works for UNet-based bundles)
            log("Falling back to generic UNet architecture")
            model = UNet(
                spatial_dims=3,
                in_channels=1,
                out_channels=num_classes,
                channels=(16, 32, 64, 128, 256),
                strides=(2, 2, 2, 2),
                num_res_units=2,
                norm="batch",
            )
            checkpoint = torch.load(str(model_path), map_location=device, weights_only=False)
            if isinstance(checkpoint, dict):
                if "state_dict" in checkpoint:
                    state_dict = checkpoint["state_dict"]
                elif "model" in checkpoint:
                    state_dict = checkpoint["model"]
                else:
                    state_dict = checkpoint
            else:
                state_dict = checkpoint

            # Strip "model." prefix if present (MONAI bundle format)
            if any(k.startswith("model.") for k in state_dict.keys()):
                state_dict = {k.replace("model.", "", 1): v for k, v in state_dict.items()}
                log("Stripped 'model.' prefix from state dict keys")

            model.load_state_dict(state_dict)

    model = model.to(device)
    model.eval()

    _model_cache[cache_key] = model
    return model


IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tiff', '.tif'}


def load_image_dir_as_volume(dir_path: str, max_slices: int = 512) -> torch.Tensor:
    """
    Stack sorted 2D image slices from a directory into a 3D volume tensor.

    Samples evenly up to max_slices rather than loading all files at once.
    A typical CT/MRI has 100-500 slices; 512 covers most real scans.
    """
    from PIL import Image as PILImage
    all_files = sorted([
        f for f in Path(dir_path).iterdir()
        if f.is_file() and not f.name.startswith('.') and f.suffix.lower() in IMAGE_EXTS
    ])
    if not all_files:
        raise ValueError(f"No image files found in {dir_path}")

    # Sample evenly if there are more files than max_slices
    if len(all_files) > max_slices:
        step = len(all_files) / max_slices
        dir_files = [all_files[int(i * step)] for i in range(max_slices)]
        log(f"Sampling {max_slices} of {len(all_files)} slices (step={step:.1f})")
    else:
        dir_files = all_files

    slices = []
    target_size = None
    for f in dir_files:
        img = PILImage.open(str(f)).convert('L')  # grayscale
        if target_size is None:
            target_size = img.size  # (W, H)
        elif img.size != target_size:
            img = img.resize(target_size, PILImage.BILINEAR)
        slices.append(np.array(img, dtype=np.float32))

    # Stack: (Z, H, W) -> add channel -> (1, H, W, Z)
    volume = np.stack(slices, axis=0)            # (Z, H, W)
    volume = volume[np.newaxis, ...]              # (1, Z, H, W)
    volume = np.transpose(volume, (0, 2, 3, 1))  # (1, H, W, Z)

    # Normalize to [0, 1]
    vmin, vmax = volume.min(), volume.max()
    if vmax > vmin:
        volume = (volume - vmin) / (vmax - vmin)

    log(f"Stacked {len(slices)} slices into volume shape {volume.shape}")
    return torch.from_numpy(volume)


DEFAULT_PIXDIM = (1.5, 1.5, 2.0)
DEFAULT_INTENSITY = {"type": "range", "a_min": -57, "a_max": 164}


def intensity_transforms(intensity: Dict[str, Any]) -> list:
    """Intensity steps matching the bundle's own preprocessing."""
    if intensity.get("type") == "normalize":
        # wholeBody bundle: z-score on non-zero voxels, then scale to [-1, 1]
        return [NormalizeIntensity(nonzero=True), ScaleIntensity(minv=-1.0, maxv=1.0)]
    if intensity.get("type") == "normalize_channelwise":
        # BraTS bundle: z-score per MRI sequence, on non-zero (brain) voxels
        return [NormalizeIntensity(nonzero=True, channel_wise=True)]
    if intensity.get("type") == "scale_normalize":
        # MRI bundles (prostate_mri_anatomy): scale to [0, 1], then z-score
        return [ScaleIntensity(minv=0.0, maxv=1.0), NormalizeIntensity()]
    return [ScaleIntensityRange(a_min=intensity["a_min"], a_max=intensity["a_max"],
                                b_min=0.0, b_max=1.0, clip=True)]


def padding_transforms(intensity: Dict[str, Any]) -> list:
    """Before resampling: set values below air (-1024 HU) to air.
    Scanner padding outside the field of view (e.g. GE -3024 HU) otherwise skews the
    wholeBody normalisation. The windowed models clip anyway, so only 'normalize' needs it."""
    if intensity.get("type") == "normalize":
        return [ThresholdIntensity(threshold=-1024, above=True, cval=-1024)]
    return []


def channel_transforms(info: Dict[str, Any]) -> list:
    """Single-channel models given a multi-channel volume (e.g. MSD prostate T2 + ADC): keep the
    channel the model was trained on. Single-channel input passes through unchanged."""
    if "use_channel" not in info:
        return []
    c = info["use_channel"]

    def pick(img):
        if img.shape[0] > 1:
            log(f"Input has {img.shape[0]} channels - using channel {c}")
            return img[c:c + 1]
        return img
    return [Lambda(pick)]


def crop_transforms(info: Dict[str, Any]) -> list:
    """Axial center crop the bundle expects (fraction cut on each side of x and y)."""
    m = info.get("center_crop_xy")
    if not m:
        return []
    return [CenterScaleCrop(roi_scale=(1 - 2 * m, 1 - 2 * m, 1.0))]


def keep_largest_component(output: torch.Tensor, labels: List[int]) -> torch.Tensor:
    """Bundle postprocessing: keep the largest connected component per label.
    output: [1, C, ...] logits; returns a one-hot [1, C, ...] tensor of the cleaned argmax."""
    num_classes = output.shape[1]
    lab = torch.argmax(output, dim=1)  # [1, ...]
    lab = KeepLargestConnectedComponent(applied_labels=labels, is_onehot=False)(lab)
    onehot = torch.nn.functional.one_hot(lab[0].long(), num_classes)  # [..., C]
    return onehot.permute(-1, *range(onehot.ndim - 1)).unsqueeze(0).float()


def brats_regions_to_onehot(output: torch.Tensor) -> torch.Tensor:
    """BraTS bundle postprocessing: sigmoid > 0.5 on the 3 overlapping regions (0 tumour core,
    1 whole tumour, 2 enhancing), then one label per voxel: enhancing -> 3, else core -> 1
    (necrotic / non-enhancing), else whole tumour -> 2 (edema). Returns one-hot [1, 4, ...]."""
    r = torch.sigmoid(output[0].float()) > 0.5
    lab = torch.where(r[2], 3, torch.where(r[0], 1, torch.where(r[1], 2, 0)))
    onehot = torch.nn.functional.one_hot(lab.long(), 4)
    return onehot.permute(-1, *range(onehot.ndim - 1)).unsqueeze(0).float()


def available_ram_bytes() -> int:
    """Free RAM from /proc/meminfo (psutil isn't installed in this venv). 0 if unknown."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def fits_in_memory(image: torch.Tensor, num_classes: int, device: torch.device) -> bool:
    """Rough check: can the sliding-window output (output + count buffer, float32) fit
    on the GPU, or in RAM for the existing CPU fallback?"""
    voxels = 1
    for s in image.shape[1:]:
        voxels *= int(s)
    needed = 2 * num_classes * voxels * 4
    ram_free = available_ram_bytes()
    gpu_free = torch.cuda.mem_get_info()[0] if device.type == "cuda" else 0
    log(f"High-res output needs ~{needed / 1e9:.1f} GB | GPU free {gpu_free / 1e9:.1f} GB | RAM free {ram_free / 1e9:.1f} GB")
    return needed < 0.8 * gpu_free or needed < 0.6 * ram_free


def preprocess_image(image_path: str, model_name: str = None,
                     pixdim: tuple = DEFAULT_PIXDIM,
                     intensity: Optional[Dict[str, Any]] = None) -> torch.Tensor:
    """Preprocess an image for inference using model-specific transforms."""
    intensity = intensity or DEFAULT_INTENSITY
    is_dir = os.path.isdir(image_path)
    ext = "" if is_dir else Path(image_path).suffix.lower()
    if not is_dir and image_path.endswith('.nii.gz'):
        ext = '.nii.gz'

    # Directory of 2D image slices: stack into 3D volume
    if is_dir:
        dir_files = [f for f in Path(image_path).iterdir() if f.is_file() and not f.name.startswith('.')]
        if dir_files and dir_files[0].suffix.lower() in IMAGE_EXTS:
            return load_image_dir_as_volume(image_path)

    # Build preprocessing pipeline
    if not is_dir and ext in IMAGE_EXTS:
        # Single 2D image - expand to pseudo-3D
        transforms = Compose([
            LoadImage(image_only=True, reader=PILReader()),
            EnsureChannelFirst(),
            ScaleIntensity(),
            Resize(spatial_size=[96, 96]),
            EnsureType(),
        ])
        image = transforms(image_path)
        # Repeat along depth to create a 3D volume (1, H, W, D)
        image = image.unsqueeze(-1).repeat(1, 1, 1, 96)
    else:
        # 3D medical image (CT or MRI)
        info = MODEL_REGISTRY.get(model_name, {})
        transforms = Compose([
            LoadImage(image_only=True),
            EnsureChannelFirst(),
            *channel_transforms(info),
            *padding_transforms(intensity),
            Orientation(axcodes="RAS"),
            *crop_transforms(info),
            Spacing(pixdim=pixdim, mode="bilinear"),
            *intensity_transforms(intensity),
            EnsureType(),
        ])
        image = transforms(image_path)

    return image


def _mask_output_dir() -> Path:
    """Folder for saved masks. Uses MONAI_MASK_DIR if set, else orchestrator/data/segmentations."""
    override = os.environ.get("MONAI_MASK_DIR")
    if override:
        out = Path(override)
    else:
        app_root = os.environ.get("APP_ROOT")
        base = Path(app_root) / "orchestrator" / "data" if app_root else Path(__file__).parent
        out = base / "segmentations"
    out.mkdir(parents=True, exist_ok=True)
    return out


def save_segmentation_mask(
    output: torch.Tensor,
    affine: Optional[np.ndarray],
    image_path: str,
    model_name: str,
) -> Optional[str]:
    """Save the predicted mask as NIfTI on the model's resampled grid. Returns the path, or None on error."""
    try:
        import nibabel as nib
        from datetime import datetime

        is_binary = output.shape[1] == 1
        depth = output.shape[-1]
        label_map = np.zeros(tuple(output.shape[2:]), dtype=np.uint8)
        chunk_size = 16  # process in chunks to save memory
        for z in range(0, depth, chunk_size):
            chunk = output[..., z:z + chunk_size]
            if is_binary:
                pred = (chunk.squeeze(1) > 0)
            else:
                pred = torch.argmax(chunk, dim=1)
            label_map[..., z:z + chunk_size] = pred.cpu().numpy().squeeze(0).astype(np.uint8)
            del chunk, pred

        if affine is None:
            affine = np.diag([1.5, 1.5, 2.0, 1.0])

        stem = Path(image_path.rstrip("/")).name
        for suffix in (".nii.gz", ".nii", ".dcm"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = _mask_output_dir() / f"{stem}_{model_name}_{stamp}_mask.nii.gz"

        nib.save(nib.Nifti1Image(label_map, np.asarray(affine, dtype=np.float64)), str(out_path))
        log(f"Saved segmentation mask to {out_path}")
        return str(out_path)
    except Exception as e:
        log(f"Failed to save segmentation mask: {e}")
        return None


def postprocess_segmentation(
    output: torch.Tensor,
    labels: Dict[int, str],
    voxel_spacing_mm: Optional[tuple] = None,
) -> Dict[str, Any]:
    """Post-process segmentation output in depth slices to avoid large memory allocation.

    voxel_spacing_mm: (x, y, z) spacing in mm after resampling, e.g. (1.5, 1.5, 2.0).
    When provided, volume_cm3 is computed for each structure.
    """
    is_binary = output.shape[1] == 1
    depth = output.shape[-1]
    total_voxels = output.shape[2] * output.shape[3] * depth
    chunk_size = 16  # slices per chunk - keeps peak memory ~chunk_size/depth of full tensor

    # Voxel volume in cm³ (1 cm³ = 1000 mm³)
    voxel_vol_cm3: Optional[float] = None
    if voxel_spacing_mm is not None:
        mm3_per_voxel = voxel_spacing_mm[0] * voxel_spacing_mm[1] * voxel_spacing_mm[2]
        voxel_vol_cm3 = mm3_per_voxel / 1000.0

    # Accumulate voxel counts per label across all chunks
    label_counts: Dict[int, int] = {}
    foreground_count = 0
    output_shape = list(output.shape[2:])  # [H, W, D]

    for z in range(0, depth, chunk_size):
        chunk = output[..., z:z + chunk_size]  # [1, C, H, W, chunk]

        if is_binary:
            pred_chunk = (chunk.squeeze(1) > 0).long()  # [1, H, W, chunk]
        else:
            pred_chunk = torch.argmax(chunk, dim=1)  # [1, H, W, chunk]

        del chunk
        pred_np = pred_chunk.cpu().numpy().squeeze(0)  # [H, W, chunk]
        del pred_chunk

        foreground_count += int((pred_np > 0).sum())
        for label_id in labels:
            label_counts[label_id] = label_counts.get(label_id, 0) + int((pred_np == label_id).sum())

        del pred_np

    del output

    detected_structures = []
    for label_id, label_name in labels.items():
        voxel_count = label_counts.get(label_id, 0)
        if voxel_count > 0:
            entry: Dict[str, Any] = {
                "label_id": label_id,
                "name": label_name,
                "voxel_count": voxel_count,
                "volume_percentage": round(voxel_count / total_voxels * 100, 2),
                "detected": True,
            }
            if voxel_vol_cm3 is not None:
                entry["volume_cm3"] = round(voxel_count * voxel_vol_cm3, 2)
            detected_structures.append(entry)

    return {
        "prediction_shape": output_shape,
        "detected_structures": detected_structures,
        "total_foreground_voxels": foreground_count,
        "background_percentage": round((total_voxels - foreground_count) / total_voxels * 100, 2)
    }


# --- MCP Tools ---

@mcp.tool()
def get_monai_info() -> Dict[str, Any]:
    """Get MONAI system information including version, CUDA availability, and GPU details."""
    return {
        "version": monai.__version__,
        "pytorch_version": torch.__version__,
        "cuda_available": torch.cuda.is_available(),
        "cuda_version": torch.version.cuda if torch.cuda.is_available() else None,
        "gpu_count": torch.cuda.device_count() if torch.cuda.is_available() else 0,
        "gpu_names": [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())] if torch.cuda.is_available() else [],
        "bundle_directory": str(BUNDLE_ROOT),
        "cached_models": list(_model_cache.keys())
    }


@mcp.tool()
def analyze_image(
    image_path: Annotated[str, Field(description="Path to the medical image file or DICOM series directory")],
) -> Dict[str, Any]:
    """Analyze a medical image to detect its type, modality (CT/MRI/X-ray), and characteristics. Call this FIRST to understand what kind of image you're working with."""
    path = image_path
    is_dir = os.path.isdir(path)
    if not os.path.exists(path) and not is_dir:
        return {"error": f"File not found: {path}", "path": path}

    try:
        load_path = path
        ext = Path(path).suffix.lower() if not is_dir else ""

        # For directories, check if it's an image slice directory or DICOM series
        num_dir_files = 0
        if is_dir:
            dir_files = sorted([f for f in Path(path).iterdir() if f.is_file() and not f.name.startswith('.')])
            if not dir_files:
                return {"error": "Directory is empty", "path": path}
            num_dir_files = len(dir_files)
            sample_ext = dir_files[0].suffix.lower()
            if sample_ext in IMAGE_EXTS:
                # Sample a small subset of slices for analysis (not all files)
                image_array = load_image_dir_as_volume(path, max_slices=20).numpy()
                detection = detect_modality_from_metadata(image_array, path, is_dir=False)
                detection["file_format"] = f"Image slice directory ({num_dir_files} slices)"
                detection["is_3d"] = True
                modalities = detection.get("detected_modalities", [])
                primary_modality = modalities[0] if modalities else "unknown"
                recommended = get_recommended_models(primary_modality)
                return {
                    "path": path,
                    "shape": [int(s) for s in image_array.shape],
                    "dtype": str(image_array.dtype),
                    "analysis": detection,
                    "statistics": {
                        "min": float(image_array.min()),
                        "max": float(image_array.max()),
                        "mean": float(image_array.mean()),
                        "std": float(image_array.std())
                    },
                    "recommended_models": recommended,
                    "metadata_keys": [],
                    "ready_for_inference": True
                }

        if ext in IMAGE_EXTS:
            loader = LoadImage(image_only=False, reader=PILReader())
        else:
            loader = LoadImage(image_only=False)

        image_data = loader(load_path)

        if isinstance(image_data, tuple):
            image_array, metadata = image_data
        else:
            image_array = image_data
            metadata = {}

        if hasattr(image_array, 'numpy'):
            image_array = image_array.numpy()

        detection = detect_modality_from_metadata(image_array, path, is_dir=is_dir)
        modalities = detection.get("detected_modalities", [])
        primary_modality = modalities[0] if modalities else "unknown"
        recommended = get_recommended_models(primary_modality)

        return {
            "path": path,
            "shape": [int(s) for s in image_array.shape],
            "dtype": str(image_array.dtype),
            "analysis": detection,
            "statistics": {
                "min": float(image_array.min()),
                "max": float(image_array.max()),
                "mean": float(image_array.mean()),
                "std": float(image_array.std())
            },
            "recommended_models": recommended,
            "metadata_keys": list(metadata.keys()) if isinstance(metadata, dict) else [],
            "ready_for_inference": detection["is_3d"] or is_dir or ext in ['.nii', '.nii.gz', '.dcm']
        }
    except Exception as e:
        return {"error": f"Failed to analyze image: {str(e)}", "path": path}


@mcp.tool()
def list_models(
    category: Annotated[Optional[str], Field(description="Filter by category: segmentation, classification, or detection")] = None,
    modality: Annotated[Optional[str], Field(description="Filter by modality: CT, MRI, or X-ray")] = None,
    body_part: Annotated[Optional[str], Field(description="Filter by body part: abdomen, chest, head, pelvis, etc.")] = None,
) -> Dict[str, Any]:
    """List available pre-trained models from the MONAI Model Zoo."""
    models = []
    for name, info in MODEL_REGISTRY.items():
        if category and info["category"].lower() != category.lower():
            continue
        if modality and info["modality"].lower() != modality.lower():
            continue
        if body_part and info["body_part"].lower() != body_part.lower():
            continue

        # Check if model is downloaded
        bundle_path = BUNDLE_ROOT / info["bundle_name"]
        is_downloaded = bundle_path.exists()

        models.append({
            "name": name,
            "category": info["category"],
            "modality": info["modality"],
            "body_part": info["body_part"],
            "description": info["description"],
            "labels": info.get("labels", {}),
            "downloaded": is_downloaded,
            "input_size": info.get("input_size", [96, 96, 96])
        })

    return {
        "total": len(models),
        "filters_applied": {"category": category, "modality": modality, "body_part": body_part},
        "models": models
    }


@mcp.tool()
def download_model(
    model_name: Annotated[str, Field(description="Name of the model from list_models()")],
) -> Dict[str, Any]:
    """Download a pre-trained model bundle from MONAI Model Zoo. Must be called before run_inference if the model hasn't been downloaded yet."""
    model_name = _resolve_model_name(model_name)
    if model_name not in MODEL_REGISTRY:
        return {
            "error": f"Unknown model: {model_name}",
            "available_models": list(MODEL_REGISTRY.keys())
        }

    model_info = MODEL_REGISTRY[model_name]
    bundle_name = model_info["bundle_name"]
    bundle_path = BUNDLE_ROOT / bundle_name

    if bundle_path.exists():
        return {
            "status": "already_downloaded",
            "model_name": model_name,
            "path": str(bundle_path)
        }

    try:
        log(f"Downloading {bundle_name} from MONAI Model Zoo...")

        # Aggressively redirect stdout to stderr for the duration of the download.
        # MONAI's download adds its own logging handlers after basicConfig, so we
        # must swap sys.stdout itself to prevent any output from reaching the
        # stdio JSON-RPC channel.
        import logging

        # Flush anything pending before swapping
        sys.stdout.flush()
        original_stdout = sys.stdout
        sys.stdout = sys.stderr

        try:
            # Also redirect all logging handlers to stderr
            logging.root.handlers.clear()
            logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)

            download(
                name=bundle_name,
                bundle_dir=str(BUNDLE_ROOT),
                source="monaihosting"
            )
        finally:
            sys.stdout.flush()
            sys.stdout = original_stdout

        return {
            "status": "downloaded",
            "model_name": model_name,
            "path": str(bundle_path),
            "description": model_info["description"]
        }
    except Exception as e:
        return {
            "error": f"Failed to download model: {str(e)}",
            "model_name": model_name
        }


@mcp.tool()
def run_inference(
    image_path: Annotated[str, Field(description="Path to the input medical image file or DICOM series directory")],
    model_name: Annotated[str, Field(description="Name of the model to use (from list_models). Call download_model() first if not yet downloaded.")],
) -> Dict[str, Any]:
    """Run inference on a medical image using a MONAI pre-trained model. Use analyze_image() first to determine the right model. 3D images (NIfTI, DICOM) give best results; 2D images are converted to pseudo-3D."""
    if not os.path.exists(image_path) and not os.path.isdir(image_path):
        return {"error": f"Image not found: {image_path}"}

    model_name = _resolve_model_name(model_name)
    if model_name not in MODEL_REGISTRY:
        return {
            "error": f"Unknown model: {model_name}",
            "available_models": list(MODEL_REGISTRY.keys())
        }

    model_info = MODEL_REGISTRY[model_name]
    bundle_name = model_info["bundle_name"]
    bundle_path = BUNDLE_ROOT / bundle_name

    if not bundle_path.exists():
        return {
            "error": f"Model not downloaded. Call download_model('{model_name}') first.",
            "model_name": model_name
        }

    try:
        # Redirect stdout to stderr for the entire inference block.
        # PyTorch/MONAI may print warnings to stdout, which corrupts the
        # stdio JSON-RPC channel the MCP client reads from.
        sys.stdout.flush()
        _orig_stdout = sys.stdout
        sys.stdout = sys.stderr

        try:
            return _run_inference_inner(image_path, model_name)
        finally:
            sys.stdout.flush()
            sys.stdout = _orig_stdout

    except BaseException as e:
        import traceback
        log(f"Inference failed ({type(e).__name__}): {str(e)}\n{traceback.format_exc()}")
        return {
            "error": f"Inference failed: {str(e)}",
            "traceback": traceback.format_exc(),
            "model_name": model_name,
            "image_path": image_path
        }


def _run_inference_inner(image_path: str, model_name: str) -> Dict[str, Any]:
    """Inner inference logic, called with stdout already redirected to stderr."""
    if not os.path.exists(image_path) and not os.path.isdir(image_path):
        return {"error": f"Image not found: {image_path}"}

    model_name = _resolve_model_name(model_name)
    if model_name not in MODEL_REGISTRY:
        return {
            "error": f"Unknown model: {model_name}",
            "available_models": list(MODEL_REGISTRY.keys())
        }

    model_info = MODEL_REGISTRY[model_name]
    bundle_name = model_info["bundle_name"]
    bundle_path = BUNDLE_ROOT / bundle_name

    if not bundle_path.exists():
        return {
            "error": f"Model not downloaded. Call download_model('{model_name}') first.",
            "model_name": model_name
        }

    try:
        if torch.cuda.is_available():
            device = torch.device("cuda")
        else:
            device = torch.device("cpu")
        log(f"Running inference on {device}...")

        # Preprocess with the model's own spacing/intensity (no resize - sliding window handles size)
        log("Preprocessing image...")
        pixdim = model_info.get("pixdim", DEFAULT_PIXDIM)
        intensity = model_info.get("intensity", DEFAULT_INTENSITY)
        image = preprocess_image(image_path, model_name, pixdim=pixdim, intensity=intensity)

        # Switch to the bundle's low-res model only if the high-res output won't fit in memory
        weights_file = None
        resolution = "high"
        lowres = model_info.get("lowres")
        if lowres and image.ndim == 4 and not fits_in_memory(image, model_info.get("num_classes", 2), device):
            log(f"High-res output too large for available memory - using low-res model ({lowres['pixdim']} mm)")
            pixdim = lowres["pixdim"]
            weights_file = lowres["weights"]
            resolution = "low"
            image = preprocess_image(image_path, model_name, pixdim=pixdim, intensity=intensity)

        # Load the model
        log(f"Loading model from {bundle_path}...")
        model = load_model_from_bundle(bundle_path, model_name, device, weights_file=weights_file)

        # Keep the affine so the saved mask lines up with the image
        _affine = getattr(image, "affine", None)
        if _affine is not None:
            _affine = np.asarray(_affine.cpu() if hasattr(_affine, "cpu") else _affine)

        # Add batch dimension and move to device
        image = image.unsqueeze(0).to(device)
        log(f"Input tensor shape: {image.shape}")

        # Run inference using sliding window (handles any size input)
        roi_size = model_info.get("input_size", [96, 96, 96])
        sw_batch_size = model_info.get("sw_batch_size", 2)
        overlap = model_info.get("overlap", 0.5)
        log(f"Running sliding window inference with ROI={roi_size}, sw_batch={sw_batch_size}, overlap={overlap}...")

        # Verify that the image spatial dimensions match the model's ROI.
        # image shape after unsqueeze: [batch, channel, *spatial_dims]
        num_spatial_dims = image.ndim - 2
        roi_ndim = len(roi_size)
        if num_spatial_dims != roi_ndim:
            return {
                "error": (
                    f"Image has {num_spatial_dims} spatial dimension(s) (shape {list(image.shape)}) "
                    f"but {model_name} requires {roi_ndim}D input (ROI {roi_size}). "
                    f"A single 2D slice cannot be processed by a 3D volumetric model."
                ),
                "image_shape": list(image.shape),
                "required_roi": roi_size,
            }

        # Log available RAM so we can diagnose OOM crashes from server logs
        try:
            import psutil
            vm = psutil.virtual_memory()
            num_classes = model_info.get("num_classes", 2)
            spatial_voxels = 1
            for s in image.shape[2:]:
                spatial_voxels *= int(s)
            est_bytes = 2 * num_classes * spatial_voxels * 4  # output + count buf, float32
            log(
                f"RAM: {vm.available / 1e9:.1f} GB available / {vm.total / 1e9:.1f} GB total | "
                f"est. output buffers: {est_bytes / 1e9:.2f} GB"
            )
        except Exception:
            pass

        def _run_sliding_window(img, mdl, dev):
            with torch.no_grad():
                return sliding_window_inference(
                    img,
                    roi_size=roi_size,
                    sw_batch_size=sw_batch_size,
                    predictor=mdl,
                    overlap=overlap,
                    mode=model_info.get("sw_mode", "constant"),
                    padding_mode=model_info.get("sw_padding_mode", "constant"),
                )

        try:
            output = _run_sliding_window(image, model, device)
        except torch.OutOfMemoryError:
            log("CUDA out of memory - retrying on CPU (this will be slower)...")
            torch.cuda.empty_cache()
            # Evict from cache so it reloads on CPU
            cache_key = f"{model_name}_{device}_{weights_file or 'default'}"
            _model_cache.pop(cache_key, None)
            device = torch.device("cpu")
            model = model.cpu()
            image = image.cpu()
            output = _run_sliding_window(image, model, device)

        log(f"Output tensor shape: {output.shape}")

        # Move output to CPU before postprocessing to free GPU memory.
        # Softmax over 105 classes on a large volume (e.g. 258x258x126) needs
        # ~3 GiB extra VRAM which exceeds most consumer GPUs.
        if output.device.type == 'cuda':
            torch.cuda.empty_cache()
            output = output.cpu()

        if model_info.get("output_activation") == "brats_regions":
            output = brats_regions_to_onehot(output)

        if model_info.get("keep_largest"):
            output = keep_largest_component(output, model_info["keep_largest"])

        # Determine voxel spacing: set for 3D medical images (NIfTI, DICOM), None for 2D inputs
        _is_dir = os.path.isdir(image_path)
        _ext = "" if _is_dir else Path(image_path).suffix.lower()
        if not _is_dir and image_path.endswith('.nii.gz'):
            _ext = '.nii.gz'
        if not _is_dir and _ext in IMAGE_EXTS:
            # 2D pseudo-3D: no physical voxel spacing
            _voxel_spacing: Optional[tuple] = None
        elif _is_dir:
            _dir_files = [f for f in Path(image_path).iterdir() if f.is_file() and not f.name.startswith('.')]
            if _dir_files and _dir_files[0].suffix.lower() in IMAGE_EXTS:
                # 2D image directory: no physical spacing
                _voxel_spacing = None
            else:
                # DICOM series directory: resampled to the model's spacing
                _voxel_spacing = tuple(pixdim)
        else:
            # NIfTI or single DICOM: resampled to the model's spacing
            _voxel_spacing = tuple(pixdim)

        # Post-process based on model type
        mask_path: Optional[str] = None
        if model_info["category"] == "segmentation":
            # Only save masks for 3D scans
            if _voxel_spacing is not None:
                mask_path = save_segmentation_mask(output, _affine, image_path, model_name)
            results = postprocess_segmentation(output, model_info.get("labels", {}), voxel_spacing_mm=_voxel_spacing)
            if mask_path:
                results["mask_path"] = mask_path
        else:
            # For detection/classification, return raw predictions
            output_np = output.cpu().numpy()
            results = {
                "raw_output_shape": list(output_np.shape),
                "max_activation": float(output_np.max()),
                "mean_activation": float(output_np.mean())
            }

        return {
            "status": "success",
            "model_used": model_name,
            "model_type": model_info["category"],
            "input_image": image_path,
            "input_shape": list(image.shape),
            "device_used": str(device),
            "resolution": resolution,
            "voxel_spacing_mm": list(pixdim),
            "results": results,
            "labels": model_info.get("labels", {})
        }

    except BaseException as e:
        import traceback
        log(f"Inference failed ({type(e).__name__}): {str(e)}\n{traceback.format_exc()}")
        return {
            "error": f"Inference failed: {str(e)}",
            "traceback": traceback.format_exc(),
            "model_name": model_name,
            "image_path": image_path
        }


@mcp.tool()
def list_transforms(
    category: Annotated[Optional[str], Field(description="Filter by: spatial, intensity, crop, or utility")] = None,
) -> Dict[str, Any]:
    """List available MONAI transforms for image preprocessing."""
    transforms = {
        "spatial": ["Resize", "Rotate", "Flip", "Zoom", "RandAffine", "RandRotate", "Spacing", "Orientation"],
        "intensity": ["ScaleIntensity", "NormalizeIntensity", "ThresholdIntensity", "RandGaussianNoise", "RandAdjustContrast"],
        "crop": ["CenterCrop", "RandCrop", "CropForeground", "RandSpatialCrop", "SpatialPad"],
        "utility": ["LoadImage", "EnsureChannelFirst", "ToTensor", "Compose", "Lambda", "EnsureType"],
    }

    if category and category in transforms:
        return {
            "category": category,
            "transforms": transforms[category]
        }
    return {
        "available_categories": list(transforms.keys()),
        "all_transforms": transforms
    }


# --- Entry Point ---

if __name__ == "__main__":
    mcp.run(transport="stdio")
