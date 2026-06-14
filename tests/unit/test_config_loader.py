"""Unit tests for config loading and validation.

These run without any infrastructure: they parse the shipped YAML and exercise
the validation paths with in-memory/temp inputs. Deterministic and fast.
"""

from __future__ import annotations

import textwrap

import pytest

from fleetlm.config import (
    ConfigError,
    load_dcgm_targets,
    load_gpu_pinning,
    load_metrics_map,
    load_thresholds,
    load_vllm_targets,
    load_yaml,
)


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(textwrap.dedent(text))
    return str(p)


def test_shipped_metrics_map_is_valid_and_complete(config_dir):
    mm = load_metrics_map(str(config_dir / "metrics_map.yml"))
    assert mm.model_label == "model_name"
    # Canonical names the rest of the stack relies on.
    assert mm.vllm["requests_waiting"] == "vllm:num_requests_waiting"
    assert mm.dcgm["tensor_active"] == "DCGM_FI_PROF_PIPE_TENSOR_ACTIVE"
    names = mm.canonical_metric_names()
    assert "vllm:generation_tokens_total" in names
    assert "DCGM_FI_DEV_FB_USED" in names


def test_shipped_thresholds_are_valid(config_dir):
    th = load_thresholds(str(config_dir / "thresholds.yml"))
    assert th.min_inflight_for_throughput_alert >= 1.0
    assert th.model_down_for.endswith("m")


def test_efficiency_roles_are_optional_not_required(tmp_path):
    """The v1 efficiency metrics (prefix/mm cache, preemptions, phase histograms)
    are ADDITIVE — a metrics_map with only the required roles must still load, so an
    older vLLM that lacks them is not broken. Guards that promise."""
    p = tmp_path / "mm.yml"
    p.write_text(
        textwrap.dedent(
            """
            model_label: model_name
            vllm:
              requests_running: vllm:num_requests_running
              requests_waiting: vllm:num_requests_waiting
              kv_cache_usage: vllm:kv_cache_usage_perc
              ttft_seconds: vllm:time_to_first_token_seconds
              inter_token_latency_seconds: vllm:inter_token_latency_seconds
              e2e_latency_seconds: vllm:e2e_request_latency_seconds
              queue_time_seconds: vllm:request_queue_time_seconds
              prompt_tokens_total: vllm:prompt_tokens_total
              generation_tokens_total: vllm:generation_tokens_total
              request_success_total: vllm:request_success_total
            dcgm:
              gpu_temp: DCGM_FI_DEV_GPU_TEMP
              tensor_active: DCGM_FI_PROF_PIPE_TENSOR_ACTIVE
              gr_engine_active: DCGM_FI_PROF_GR_ENGINE_ACTIVE
              power_usage: DCGM_FI_DEV_POWER_USAGE
              vram_used: DCGM_FI_DEV_FB_USED
              vram_free: DCGM_FI_DEV_FB_FREE
            """
        )
    )
    mm = load_metrics_map(str(p))  # must not raise
    assert "prompt_tokens_cached_total" not in mm.vllm
    assert "num_preemptions_total" not in mm.vllm


def test_metrics_map_missing_role_is_rejected(tmp_path):
    p = tmp_path / "mm.yml"
    p.write_text(
        textwrap.dedent(
            """
            vllm:
              requests_running: vllm:num_requests_running
            dcgm:
              gpu_temp: DCGM_FI_DEV_GPU_TEMP
            """
        )
    )
    with pytest.raises(ConfigError) as exc:
        load_metrics_map(str(p))
    assert "missing required roles" in str(exc.value)


def test_thresholds_unknown_key_is_rejected(tmp_path):
    p = tmp_path / "th.yml"
    p.write_text("queue_depth_warn: 20\nbogus_key: 1\n")
    with pytest.raises(ConfigError) as exc:
        load_thresholds(str(p))
    assert "unknown threshold keys" in str(exc.value)


def test_load_yaml_missing_file(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_yaml(str(tmp_path / "nope.yml"))
    assert "not found" in str(exc.value)


def test_load_yaml_rejects_non_mapping(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("- just\n- a\n- list\n")
    with pytest.raises(ConfigError):
        load_yaml(str(p))


def test_load_yaml_rejects_invalid_syntax(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("key: [unclosed\n")  # malformed YAML
    with pytest.raises(ConfigError) as exc:
        load_yaml(str(p))
    assert "invalid YAML" in str(exc.value)


def test_load_yaml_empty_file_is_empty_dict(tmp_path):
    p = tmp_path / "empty.yml"
    p.write_text("")  # None document -> {}
    assert load_yaml(str(p)) == {}


def test_gpu_pinning_entry_must_be_mapping(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_gpu_pinning(_write(tmp_path, "p.yml", "pinning:\n  - just-a-string\n"))
    assert "each entry must be a mapping" in str(exc.value)


# ---- metrics_map validation branches ----

def test_metrics_map_section_must_be_mapping(tmp_path):
    p = _write(tmp_path, "mm.yml", "vllm: not_a_mapping\ndcgm: {}\n")
    with pytest.raises(ConfigError) as exc:
        load_metrics_map(p)
    assert "mapping of role" in str(exc.value)


def test_metrics_map_empty_metric_name_rejected(tmp_path):
    p = _write(tmp_path, "mm.yml", "vllm:\n  requests_running: ''\n")
    with pytest.raises(ConfigError) as exc:
        load_metrics_map(p)
    assert "non-empty string" in str(exc.value)


def test_metrics_map_bad_model_label_rejected(tmp_path):
    p = _write(
        tmp_path,
        "mm.yml",
        """
        model_label: [not, a, string]
        vllm: {requests_running: a, requests_waiting: b, kv_cache_usage: c,
               ttft_seconds: d, inter_token_latency_seconds: e, e2e_latency_seconds: f,
               queue_time_seconds: g, prompt_tokens_total: h, generation_tokens_total: i,
               request_success_total: j}
        dcgm: {gpu_temp: a, tensor_active: b, gr_engine_active: c, power_usage: d,
               vram_used: e, vram_free: f}
        """,
    )
    with pytest.raises(ConfigError) as exc:
        load_metrics_map(p)
    assert "model_label" in str(exc.value)


# ---- load_vllm_targets validation branches ----

def test_vllm_targets_requires_nonempty_instances(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_vllm_targets(_write(tmp_path, "t.yml", "instances: []\n"))
    assert "non-empty 'instances:'" in str(exc.value)


def test_vllm_targets_entry_must_be_mapping(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_vllm_targets(_write(tmp_path, "t.yml", "instances:\n  - just-a-string\n"))
    assert "must be a mapping" in str(exc.value)


def test_vllm_targets_missing_field(tmp_path):
    p = _write(tmp_path, "t.yml", "instances:\n  - {instance: a, model: m, host: h}\n")  # no port
    with pytest.raises(ConfigError) as exc:
        load_vllm_targets(p)
    assert "missing required field 'port'" in str(exc.value)


def test_vllm_targets_duplicate_instance(tmp_path):
    p = _write(
        tmp_path,
        "t.yml",
        """
        instances:
          - {instance: a, model: m, host: h, port: 8000}
          - {instance: a, model: m2, host: h2, port: 8001}
        """,
    )
    with pytest.raises(ConfigError) as exc:
        load_vllm_targets(p)
    assert "duplicate instance id 'a'" in str(exc.value)


def test_vllm_targets_bad_port(tmp_path):
    p = _write(tmp_path, "t.yml", "instances:\n  - {instance: a, model: m, host: h, port: notaport}\n")
    with pytest.raises(ConfigError) as exc:
        load_vllm_targets(p)
    assert "port" in str(exc.value)


# ---- load_gpu_pinning validation branches (empty is valid; malformed is not) ----

def test_gpu_pinning_missing_file_is_empty(tmp_path):
    assert load_gpu_pinning(str(tmp_path / "nope.yml")) == []


def test_gpu_pinning_pinning_must_be_list(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_gpu_pinning(_write(tmp_path, "p.yml", "pinning: not_a_list\n"))
    assert "'pinning' must be a list" in str(exc.value)


def test_gpu_pinning_missing_field(tmp_path):
    p = _write(tmp_path, "p.yml", "pinning:\n  - {instance: a, model: m}\n")  # no gpus
    with pytest.raises(ConfigError) as exc:
        load_gpu_pinning(p)
    assert "missing required field 'gpus'" in str(exc.value)


def test_gpu_pinning_gpus_must_be_nonempty_list(tmp_path):
    p = _write(tmp_path, "p.yml", "pinning:\n  - {instance: a, model: m, gpus: []}\n")
    with pytest.raises(ConfigError) as exc:
        load_gpu_pinning(p)
    assert "non-empty list" in str(exc.value)


def test_gpu_pinning_gpu_needs_hostname_and_gpu(tmp_path):
    p = _write(
        tmp_path,
        "p.yml",
        "pinning:\n  - {instance: a, model: m, gpus: [{gpu: '0'}]}\n",  # no hostname
    )
    with pytest.raises(ConfigError) as exc:
        load_gpu_pinning(p)
    assert "needs 'hostname' and 'gpu'" in str(exc.value)


# ---- load_dcgm_targets validation branches ----

def test_dcgm_targets_missing_file_is_empty(tmp_path):
    assert load_dcgm_targets(str(tmp_path / "nope.yml")) == []


def test_dcgm_targets_must_be_list(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_dcgm_targets(_write(tmp_path, "d.yml", "targets: not_a_list\n"))
    assert "'targets' must be a list" in str(exc.value)


def test_dcgm_targets_needs_host(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_dcgm_targets(_write(tmp_path, "d.yml", "targets:\n  - {port: 9400}\n"))
    assert "needs a 'host'" in str(exc.value)


def test_dcgm_targets_bad_port(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_dcgm_targets(_write(tmp_path, "d.yml", "targets:\n  - {host: h, port: nope}\n"))
    assert "port" in str(exc.value)
