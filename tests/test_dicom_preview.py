from io import BytesIO

import pytest

pydicom = pytest.importorskip("pydicom")
np = pytest.importorskip("numpy")
image = pytest.importorskip("PIL.Image")

from custody.dicom_preview import render_preview


def test_synthetic_dicom_preview():
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import (
        ExplicitVRLittleEndian,
        SecondaryCaptureImageStorage,
        generate_uid,
    )

    dataset = Dataset()
    dataset.file_meta = FileMetaDataset()
    dataset.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    dataset.SOPClassUID = SecondaryCaptureImageStorage
    dataset.SOPInstanceUID = generate_uid()
    dataset.Rows = 2
    dataset.Columns = 2
    dataset.SamplesPerPixel = 1
    dataset.PhotometricInterpretation = "MONOCHROME2"
    dataset.BitsAllocated = 16
    dataset.BitsStored = 16
    dataset.HighBit = 15
    dataset.PixelRepresentation = 0
    dataset.PixelData = np.array([[0, 100], [200, 300]], dtype="<u2").tobytes()
    buffer = BytesIO()
    dataset.save_as(buffer, enforce_file_format=True)
    preview = image.open(BytesIO(render_preview(buffer.getvalue())))
    assert preview.size == (2, 2)
    assert list(preview.tobytes()) == [0, 85, 170, 255]
