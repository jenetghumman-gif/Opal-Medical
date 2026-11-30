"""Render a bounded, synthetic DICOM instance for the local patient portal."""
from io import BytesIO


def render_preview(content: bytes) -> bytes:
    import numpy as np
    from PIL import Image
    from pydicom import dcmread
    from pydicom.pixels import apply_modality_lut, apply_voi_lut
    from pydicom.uid import ExplicitVRLittleEndian, ImplicitVRLittleEndian

    dataset = dcmread(BytesIO(content))
    if (
        dataset.file_meta.TransferSyntaxUID not in {ExplicitVRLittleEndian, ImplicitVRLittleEndian}
        or int(dataset.get("NumberOfFrames", 1)) != 1
        or not 1 <= int(dataset.Rows) <= 2048
        or not 1 <= int(dataset.Columns) <= 2048
        or dataset.SamplesPerPixel != 1
        or dataset.PhotometricInterpretation not in {"MONOCHROME1", "MONOCHROME2"}
    ):
        raise ValueError("Unsupported DICOM transfer syntax or image dimensions")
    values = apply_modality_lut(dataset.pixel_array, dataset)
    values = apply_voi_lut(values, dataset).astype(np.float64)
    low, high = float(values.min()), float(values.max())
    if not np.isfinite([low, high]).all():
        raise ValueError("Invalid DICOM pixel range")
    pixels = np.zeros(values.shape, dtype=np.uint8)
    if high > low:
        pixels = ((values - low) * (255 / (high - low))).astype(np.uint8)
    if dataset.PhotometricInterpretation == "MONOCHROME1":
        pixels = 255 - pixels
    output = BytesIO()
    Image.fromarray(pixels).save(output, format="PNG")
    return output.getvalue()
