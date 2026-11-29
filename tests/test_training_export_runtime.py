"""Cold exporter settings must not enter the three-file deployment artifact.

These tests use no native model runtime. The mock import context deliberately
writes the same settings directory observed in the real cold-import failure.
"""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from maple_vision import training


def cold_export_fixture(monkeypatch, tmp_path, *, failure=None):
    weights = tmp_path / "trusted-fixture.pt"
    weights.write_bytes(b"self-authored trusted checkpoint substitute")
    observed = {"runtime_directories": [], "staging_directories": [], "smoke_calls": 0}

    class FakeModel:
        task = "detect"
        names = {0: "player", 1: "actor_caption"}

        def __init__(self, path, **kwargs):
            self.path = Path(path)
            assert self.path.read_bytes() == weights.read_bytes()
            observed["staging_directories"].append(self.path.parent)
            assert not observed["runtime_directories"][-1].is_relative_to(self.path.parent)

        def export(self, **kwargs):
            path = self.path.with_suffix(".onnx")
            path.write_bytes(b"independent fake local ONNX bytes")
            if failure == "native_export":
                raise RuntimeError("independent native export failure")
            return str(path)

    @contextmanager
    def cold_runtime(directory):
        # Do not clean this directory here: the production export operation owns
        # its lifetime and must remove it on both success and failure.
        directory = Path(directory)
        observed["runtime_directories"].append(directory)
        settings = directory / "ultralytics/Ultralytics/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"cold_import_settings":true}\n')
        yield None, SimpleNamespace(YOLO=FakeModel)

    class FakeSession:
        def __init__(self, model, **kwargs):
            assert Path(model).read_bytes() == b"independent fake local ONNX bytes"

        def get_inputs(self):
            return [SimpleNamespace(name="images", shape=[1, 3, 512, 512])]

        def run(self, names, inputs):
            observed["smoke_calls"] += 1
            assert set(inputs) == {"images"}
            tensor = inputs["images"]
            assert tensor.shape == (1, 3, 512, 512) and tensor.dtype == np.float32
            assert not tensor.any()
            if failure == "smoke":
                raise RuntimeError("independent smoke failure")
            return [np.zeros((1, 6, 3), dtype=np.float32)]

    onnx = SimpleNamespace(
        __version__="fixture",
        load_model=lambda *args, **kwargs: SimpleNamespace(graph=SimpleNamespace(initializer=[])),
        checker=SimpleNamespace(check_model=lambda model: None),
        TensorProto=SimpleNamespace(EXTERNAL=1),
    )
    runtime = SimpleNamespace(
        __version__="fixture",
        disable_telemetry_events=lambda: None,
        SessionOptions=SimpleNamespace,
        InferenceSession=FakeSession,
    )
    modules = {"onnx": onnx, "onnxruntime": runtime, "numpy": np}
    monkeypatch.setattr(training.importlib, "import_module", lambda name: modules[name])
    monkeypatch.setattr(training, "_offline_runtime", cold_runtime)
    monkeypatch.setattr(training, "_versions", lambda: {"python": "fixture"})
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "fixture-prior-value")
    return weights, observed


def test_cold_export_initial_settings_are_outside_exact_deployment_inventory(monkeypatch, tmp_path):
    weights, observed = cold_export_fixture(monkeypatch, tmp_path)
    output = tmp_path / "deployment"
    result = training.export_yolo(weights, output, image_size=512, scope="authorized_recordings")
    assert result["status"] == "exported" and result["output_format"] == "raw_xywh"
    assert {p.name for p in output.iterdir()} == {"model.onnx", "manifest.json", "export.json"}
    assert all(p.is_file() for p in output.iterdir())
    assert observed["smoke_calls"] == 1
    assert len(observed["runtime_directories"]) == 1
    assert not observed["runtime_directories"][0].exists()
    assert all(not path.exists() for path in observed["staging_directories"])
    assert weights.read_bytes() == b"self-authored trusted checkpoint substitute"


@pytest.mark.parametrize("failure", ["native_export", "smoke"])
def test_failed_export_cleans_private_runtime_and_never_publishes_partial_bundle(
    monkeypatch, tmp_path, failure
):
    weights, observed = cold_export_fixture(monkeypatch, tmp_path, failure=failure)
    output = tmp_path / "deployment"
    with pytest.raises(RuntimeError, match="independent"):
        training.export_yolo(weights, output, image_size=512, scope="authorized_recordings")
    assert not output.exists()
    assert len(observed["runtime_directories"]) == 1
    assert not observed["runtime_directories"][0].exists()
    assert all(not path.exists() for path in observed["staging_directories"])
    assert {p.name for p in tmp_path.iterdir()} == {weights.name}
    assert weights.read_bytes() == b"self-authored trusted checkpoint substitute"
