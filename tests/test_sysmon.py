"""시스템 상태 계산 — 실제 PC 값 없이 순수 함수만."""
import pytest

from aios import sysmon


def test_pct_clamps_and_handles_zero():
    assert sysmon.pct(50, 200) == 25.0
    assert sysmon.pct(300, 100) == 100.0
    assert sysmon.pct(-5, 100) == 0.0
    assert sysmon.pct(5, 0) == 0.0


def test_cpu_pct_divides_by_cores():
    # 2초 동안 CPU 4초 사용, 코어 8개 → 25%
    assert sysmon.cpu_pct(4.0, 2.0, 8) == 25.0
    assert sysmon.cpu_pct(1.0, 1.0, 0) == 100.0  # 코어 수를 모르면 1개로


def test_gpu_by_pid_sums_same_engine_and_takes_max_engine():
    s = {
        "pid_10_luid_0x0_0x1_phys_0_eng_0_engtype_3D": 12.0,
        "pid_10_luid_0x0_0x1_phys_0_eng_1_engtype_3D": 8.0,
        "pid_10_luid_0x0_0x1_phys_0_eng_5_engtype_VideoDecode": 15.0,
        "pid_22_luid_0x0_0x1_phys_0_eng_0_engtype_Copy": 3.5,
        "pid_33_luid_0x0_0x1_phys_0_eng_0_engtype_3D": 0.0,
        "not_a_gpu_instance": 50.0,
    }
    assert sysmon.gpu_by_pid(s) == {10: 20.0, 22: 3.5}


def test_gpu_total_from_engines():
    s = {
        "pid_1_luid_x_eng_0_engtype_3D": 30.0,
        "pid_2_luid_x_eng_0_engtype_3D": 25.0,
        "pid_2_luid_x_eng_3_engtype_Copy": 40.0,
    }
    assert sysmon.gpu_total_from_engines(s) == 55.0
    assert sysmon.gpu_total_from_engines({}) == 0.0
    assert sysmon.gpu_total_from_engines({"pid_1_x_engtype_3D": 90.0, "pid_2_x_engtype_3D": 40.0}) == 100.0


def test_parse_nvidia_smi():
    g = sysmon.parse_nvidia_smi("NVIDIA GeForce RTX 3070, 37, 1755, 8192, 50\n")
    assert g == {"name": "NVIDIA GeForce RTX 3070", "pct": 37.0, "mem_used_mb": 1755.0, "mem_total_mb": 8192.0,
                 "mem_pct": 21.4, "temp": 50.0}


@pytest.mark.parametrize("out", ["", "garbage", "GPU, N/A, 1, 2, 3", "a, 1, 2"])
def test_parse_nvidia_smi_bad_output(out):
    assert sysmon.parse_nvidia_smi(out) is None


@pytest.mark.parametrize("name, virtual", [
    ("이더넷", False), ("Wi-Fi", False), ("Ethernet 2", False),
    ("vEthernet (WSL (Hyper-V firewall))", True), ("Tailscale", True), ("Loopback Pseudo-Interface 1", True),
    ("VMware Network Adapter VMnet8", True), ("SSTAP 1", True), ("OpenVPN TAP-Windows6", True),
])
def test_virtual_nic(name, virtual):
    assert sysmon.is_virtual_nic(name) is virtual


def test_net_pct_uses_busiest_real_adapter_only():
    prev = {"이더넷": (0, 0), "Wi-Fi": (0, 0), "Tailscale": (0, 0), "vEthernet (WSL)": (0, 0)}
    # 2초 동안: 이더넷 2.5MB 받음(=10Mbps), Wi-Fi 0.25MB 보냄(=1Mbps), 가상 어댑터는 크게 흘러도 무시
    cur = {"이더넷": (0, 2_500_000), "Wi-Fi": (250_000, 0), "Tailscale": (0, 50_000_000),
           "vEthernet (WSL)": (99_000_000, 0), "새 어댑터": (5, 5)}
    speeds = {"이더넷": 100, "Wi-Fi": 300, "Tailscale": 4294, "vEthernet (WSL)": 10000}
    r = sysmon.net_pct(prev, cur, speeds, 2.0)
    assert r == {"pct": 10.0, "nic": "이더넷", "up_mbps": 1.0, "down_mbps": 10.0}


def test_net_pct_no_traffic_or_no_speed():
    assert sysmon.net_pct({}, {"이더넷": (1, 1)}, {"이더넷": 100}, 2.0)["pct"] == 0.0
    r = sysmon.net_pct({"x": (0, 0)}, {"x": (10**9, 0)}, {"x": 0}, 1.0)
    assert r["pct"] == 0.0 and r["nic"] is None


def test_counter_reset_does_not_go_negative():
    r = sysmon.net_pct({"이더넷": (1000, 1000)}, {"이더넷": (10, 10)}, {"이더넷": 100}, 1.0)
    assert r["pct"] == 0.0 and r["up_mbps"] == 0.0


def test_aios_usage_sums_web_and_brief_and_marks_rows():
    procs = [
        {"pid": 1, "name": "python.exe", "cpu": 1.5, "mem_mb": 80.0, "mem": 0.25, "gpu": 0.0, "io_mbs": 0.1},
        {"pid": 2, "name": "claude.exe", "cpu": 3.0, "mem_mb": 200.0, "mem": 0.6, "gpu": 0.0, "io_mbs": 0.2},
        {"pid": 3, "name": "python.exe", "cpu": 2.0, "mem_mb": 50.0, "mem": 0.15, "gpu": 1.0, "io_mbs": 0.0},
        {"pid": 9, "name": "python.exe", "cpu": 40.0, "mem_mb": 900.0, "mem": 3.0, "gpu": 0.0, "io_mbs": 5.0},  # 남의 것
    ]
    a = sysmon.aios_usage(procs, web={1, 2, 77}, brief={3, 2})  # 77 = 이미 끝난 자식, 2는 web 쪽으로만
    assert a["web"] == {"n": 2, "cpu": 4.5, "mem_mb": 280.0, "mem": 0.85, "gpu": 0.0, "io_mbs": 0.3}
    assert a["brief"]["n"] == 1 and a["brief"]["cpu"] == 2.0
    assert a["all"]["n"] == 3 and a["all"]["cpu"] == 6.5 and a["all"]["mem_mb"] == 330.0
    assert [p.get("aios") for p in procs] == ["web", "web", "brief", None]


def test_aios_usage_without_brief():
    a = sysmon.aios_usage([{"pid": 1, "name": "p", "cpu": 150.0, "mem_mb": 1, "mem": 0.1, "gpu": 0, "io_mbs": 0}], {1}, set())
    assert a["brief"] is None and a["all"]["cpu"] == 100.0
    assert sysmon.aios_usage([], {1}, set())["all"] is None
