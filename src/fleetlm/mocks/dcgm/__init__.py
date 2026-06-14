"""DCGM mock: serves GPU physical metrics (temp / tensor activity / power / VRAM).

One process emits the whole fleet inventory from a scenario, labeled by
(Hostname, gpu, UUID) exactly like the real NVIDIA DCGM exporter — so the
GPU<->model bridge recording rules can be exercised offline.
"""
