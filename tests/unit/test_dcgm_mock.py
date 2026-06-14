"""Unit tests for the DCGM mock (fleet scenario + render)."""

from __future__ import annotations

import pytest
from prometheus_client.parser import text_string_to_metric_families

from fleetlm.config import load_metrics_map
from fleetlm.config.errors import ConfigError
from fleetlm.mocks.dcgm.render import render
from fleetlm.mocks.dcgm.scenario import load_dcgm_scenario


@pytest.fixture(scope="module")
def mm(config_dir):
    return load_metrics_map(str(config_dir / "metrics_map.yml"))


def _samples(text):
    out = {}
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            out[(s.name, frozenset(s.labels.items()))] = s.value
    return out


def test_dev_fleet_loads_with_expected_gpus():
    sc = load_dcgm_scenario("dcgm_dev_fleet")
    assert len(sc.gpus) == 5
    # node-01 gpu1 is a pegged hw_bound GPU.
    g = next(x for x in sc.gpus if x.hostname == "gpu-node-01" and x.gpu == "1")
    assert g.tensor_active == 0.94


def test_render_is_valid_and_labeled(mm):
    sc = load_dcgm_scenario("dcgm_dev_fleet")
    text = render(mm, sc)
    samples = _samples(text)
    # Tensor activity for node-02 gpu0 (config_bound) must be LOW.
    key = (
        "DCGM_FI_PROF_PIPE_TENSOR_ACTIVE",
        frozenset(
            {"gpu": "0", "UUID": "GPU-0000-qwen", "Hostname": "gpu-node-02", "modelName": "NVIDIA H100"}.items()
        ),
    )
    assert samples[key] == 0.12
    # Temperature present for the hot GPU.
    assert any(
        name == "DCGM_FI_DEV_GPU_TEMP" and dict(lbls).get("Hostname") == "gpu-node-01"
        for (name, lbls) in samples
    )


def test_dram_active_rendered(mm):
    sc = load_dcgm_scenario("dcgm_dev_fleet")
    samples = _samples(render(mm, sc))
    # node-01 gpu1 (hw_bound 70b): high tensor AND high HBM bandwidth (compute+mem busy).
    key = (
        "DCGM_FI_PROF_DRAM_ACTIVE",
        frozenset(
            {"gpu": "1", "UUID": "GPU-0001-70b", "Hostname": "gpu-node-01", "modelName": "NVIDIA H100"}.items()
        ),
    )
    assert samples[key] == 0.82


def test_gpu_health_rendered(mm):
    sc = load_dcgm_scenario("dcgm_dev_fleet")
    samples = _samples(render(mm, sc))
    # node-01 gpu1 (hot) is HW-thermal throttled (reasons bitmask 64).
    thr = (
        "DCGM_FI_DEV_CLOCK_THROTTLE_REASONS",
        frozenset({"gpu": "1", "UUID": "GPU-0001-70b", "Hostname": "gpu-node-01", "modelName": "NVIDIA H100"}.items()),
    )
    assert samples[thr] == 64
    # node-01 gpu2 has uncorrectable (double-bit) ECC errors.
    dbe = (
        "DCGM_FI_DEV_ECC_DBE_VOL_TOTAL",
        frozenset({"gpu": "2", "UUID": "GPU-0002-70b", "Hostname": "gpu-node-01", "modelName": "NVIDIA H100"}.items()),
    )
    assert samples[dbe] == 2


def test_optional_role_absent_from_map_is_skipped(config_dir):
    # If metrics_map omits dram_active (older DCGM without DCP), render skips it.
    mm = load_metrics_map(str(config_dir / "metrics_map.yml"))
    mm.dcgm.pop("dram_active", None)
    text = render(mm, load_dcgm_scenario("dcgm_dev_fleet"))
    assert "DCGM_FI_PROF_DRAM_ACTIVE" not in text


def test_missing_required_field_rejected(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("name: bad\ngpus:\n  - {gpu: '0', uuid: x}\n")  # no hostname
    with pytest.raises(ConfigError):
        load_dcgm_scenario(str(p))


def test_scenario_not_found(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_dcgm_scenario(str(tmp_path / "nope.yml"))
    assert "not found" in str(exc.value)


def test_non_mapping_scenario_rejected(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("- just\n- a\n- list\n")
    with pytest.raises(ConfigError) as exc:
        load_dcgm_scenario(str(p))
    assert "must be a mapping" in str(exc.value)


def test_gpus_must_be_a_list(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("name: bad\ngpus: not_a_list\n")
    with pytest.raises(ConfigError) as exc:
        load_dcgm_scenario(str(p))
    assert "'gpus' must be a list" in str(exc.value)


def test_gpu_entry_must_be_a_mapping(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("name: bad\ngpus:\n  - just-a-string\n")
    with pytest.raises(ConfigError) as exc:
        load_dcgm_scenario(str(p))
    assert "each gpu must be a mapping" in str(exc.value)
