"""GPU telemetry regressions: no GPU work, including under the Windows and TCC fixtures."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))
import gpu_telemetry as gpu

WDDM = "gpu-12345678-9101-4243-8456-0123456789ff"
TCC = "gpu-12345678-9101-4243-8456-0123456789aa"


def csv_record(fields, **values):
    import csv
    from io import StringIO
    string = StringIO()
    csv.writer(string).writerow([values.get(gpu.GPU_FIELDS[field], "[N/A]") for field in fields])
    return string.getvalue()


def device(fields=gpu.GPU_FIELDS, **values):
    base = dict(uuid=WDDM.upper(), index=0, name="NVIDIA, Dock GPU", driver_model="WDDM", busy_pct=0, used_mib=9461,
                free_mib=39158, total_mib=49140, temperature_c="46.13", watts="344.49", power_limit_w=450, pstate="P0")
    return csv_record(fields, **(base | values))


def vendor_result(argv, *_args, **kwargs):
    query = argv[1]
    if query.startswith("--query-gpu="):
        out = "\ufeff" + device(query.split("=", 1)[1].split(","))
    else:
        out = f"{WDDM.upper()}, 3040, [N/A]\r\n"
    return subprocess.CompletedProcess(argv, 0, out.encode("utf-8"), b"")


class Telemetry(unittest.TestCase):
    @patch.dict(os.environ, {"PROGRAMFILES": r"C:\Program Files", "PIXEL_API_KEY": "do-not-pass-this"})
    def test_windows_program_files_and_wddm_process_memory_are_independent(self):
        trace = []
        with patch("gpu_telemetry.subprocess.run", side_effect=vendor_result) as run:
            frame = gpu.probe(gpu.Smi("nvidia-smi.exe", gpu.nvidia_env(), trace))
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"]["PROGRAMFILES"], r"C:\Program Files")
            self.assertNotIn("PIXEL_API_KEY", call.kwargs["env"])
        row = frame["gpus"][WDDM]
        self.assertEqual((row["name"], row["busy_pct"], row["used_mib"], row["free_mib"], row["total_mib"]),
                         ("NVIDIA, Dock GPU", 0, 9461, 39158, 49140))
        self.assertNotEqual(row["used_mib"], row["total_mib"] - row["free_mib"])
        self.assertEqual(row["processes"], [{"pid": 3040, "used_mib": None, "memory_state": "unavailable"}])
        self.assertEqual(gpu.admission_devices(frame)[WDDM]["compute_pids"], [3040])
        self.assertEqual([q["exit_code"] for q in trace], [0, 0])
        self.assertIn("[N/A]", trace[1]["stdout"])

    def test_missing_and_illegal_device_fields_do_not_drop_other_mapped_fields(self):
        value, complete = gpu.parse_devices(device(used_mib="[N/A]", temperature_c="[Not Supported]", watts="255 mW",
                                                  busy_pct=0, free_mib="4 GiB"), tuple(gpu.GPU_FIELDS))
        self.assertTrue(complete)
        row = value[WDDM]
        self.assertEqual((row["busy_pct"], row["total_mib"], row["pstate"]), (0, 49140, "P0"))
        for field, state in (("temperature_c", "unsupported"), ("used_mib", "unavailable"), ("watts", "invalid"), ("free_mib", "invalid")):
            self.assertIsNone(row[field])
            self.assertEqual(row["field_state"][field], state)

    def test_old_driver_rejects_optional_columns_without_losing_core_or_tcc_pids(self):
        def compat(argv, *_args, **_kwargs):
            cmd, joined = argv[1].split("=", 1)
            fields = joined.split(",")
            unsupported = next((x for x in fields if x in ("driver_model.current", "used_gpu_memory")), None)
            if unsupported:
                return subprocess.CompletedProcess(argv, 2, b"", f'Field "{unsupported}" is not a valid field to query.\n'.encode())
            out = device(fields, uuid=TCC, index=1) if cmd == "--query-gpu" else f"{TCC}, 850\n"
            return subprocess.CompletedProcess(argv, 0, out.encode(), b"")
        with patch("gpu_telemetry.subprocess.run", side_effect=compat):
            frame = gpu.probe(gpu.Smi("nvidia-smi.exe", {}))
        row = frame["gpus"][TCC]
        self.assertEqual(row["field_state"]["driver_model"], "unsupported")
        self.assertEqual(frame["queries"]["compute"]["unsupported"], ["used_gpu_memory"])
        self.assertEqual(row["processes"], [{"pid": 850, "used_mib": None, "memory_state": "unsupported"}])
        self.assertEqual(gpu.admission_devices(frame)[TCC]["compute_pids"], [850])
        row = {TCC: {"processes": []}}
        self.assertTrue(gpu.parse_processes(f"{TCC}, 850, 0\n{TCC}, 851, 412.5\n", gpu.APP_FIELDS, row))
        self.assertEqual([p["used_mib"] for p in row[TCC]["processes"]], [0, 412.5])

    def test_omitted_device_mapping_never_turns_process_visibility_into_empty(self):
        def vendor(argv, **_kwargs):
            if "--query-gpu=" in argv[1]:
                return subprocess.CompletedProcess(argv, 255, b"Driver gone\n", b"")
            return subprocess.CompletedProcess(argv, 0, f"{WDDM}, 3040, 0\r\n".encode(), b"")
        with patch("gpu_telemetry.subprocess.run", side_effect=vendor):
            frame = gpu.probe(gpu.Smi("nvidia-smi.exe", {}))
        self.assertEqual(frame["gpus"][WDDM]["processes"][0]["pid"], 3040)
        self.assertEqual(frame["queries"]["compute"]["state"], "partial")
        self.assertEqual(gpu.admission_devices(frame), {})

    def test_empty_success_is_not_partial_stderr_failure_or_stale(self):
        for data, stderr, code, expected, pid in ((b"", b"", 0, "ok", []),
                (b"", b"warning: driver inventory incomplete", 0, "partial", None),
                (f"{WDDM}, 3040".encode(), b"", 0, "partial", None),
                (f"{WDDM}, 3040, [N/A]\ninvalid\n".encode(), b"", 0, "partial", None),
                (b"Failed to initialize NVML: Unknown Error\n", b"", 255, "nvml_init_failed", None)):
            def vendor(argv, **kwargs):
                return vendor_result(argv, **kwargs) if "--query-gpu=" in argv[1] else subprocess.CompletedProcess(argv, code, data, stderr)
            with self.subTest(data=data, stderr=stderr), patch("gpu_telemetry.subprocess.run", side_effect=vendor):
                frame = gpu.probe(gpu.Smi("nvidia-smi.exe", {}))
                self.assertEqual(frame["queries"]["compute"]["state"], expected)
                self.assertEqual(gpu.admission_devices(frame)[WDDM]["compute_pids"], pid)
                if b"3040" in data:
                    self.assertEqual(frame["gpus"][WDDM]["processes"][0]["pid"], 3040)
                self.assertEqual(gpu.admission_devices(frame, monotonic=frame["started_mono"] + gpu.MAX_AGE_S + .01), {})
                self.assertEqual(gpu.admission_devices(frame, now=frame["started_at"] - .01), {})

    def test_timeout_does_not_hide_independent_device_metrics_or_publish_empty(self):
        def vendor(argv, **kwargs):
            if "--query-gpu=" in argv[1]:
                return vendor_result(argv, **kwargs)
            raise subprocess.TimeoutExpired(argv, gpu.QUERY_TIMEOUT, output=b"", stderr=b"slow driver")
        trace = []
        with patch("gpu_telemetry.subprocess.run", side_effect=vendor):
            frame = gpu.probe(gpu.Smi("nvidia-smi.exe", {}, trace))
        self.assertEqual(frame["gpus"][WDDM]["used_mib"], 9461)
        self.assertEqual(frame["queries"]["compute"]["state"], "timeout")
        self.assertIsNone(gpu.admission_devices(frame)[WDDM]["compute_pids"])
        self.assertEqual(trace[-1]["stderr"], "slow driver")

    def test_parallel_observers_share_one_sample_without_relabeling_its_age(self):
        barrier = threading.Barrier(2)
        with (tempfile.TemporaryDirectory() as td, patch.dict(os.environ, HOME=td, USERPROFILE=td),
              patch("gpu_telemetry.nvidia_smi", return_value=sys.executable),
              patch("gpu_telemetry.subprocess.run", side_effect=vendor_result) as native, ThreadPoolExecutor(2) as pool):
            def observe(_):
                barrier.wait(timeout=2)
                return gpu.public(gpu.collect_gpu())
            a, b = list(pool.map(observe, range(2)))
            self.assertEqual(a["gpu_sample"]["id"], b["gpu_sample"]["id"])
            self.assertEqual(a["gpu_sample"]["started_at"], b["gpu_sample"]["started_at"])
            self.assertEqual(a["gpus"], b["gpus"])
            self.assertEqual(len(native.call_args_list), 2)

    @unittest.skipUnless(os.name == "nt", "Win32 extended paths")
    def test_win32_extended_path_spelling_does_not_disable_sample_reuse(self):
        with (tempfile.TemporaryDirectory() as td, patch.dict(os.environ, HOME=td, USERPROFILE=td),
              patch("gpu_telemetry.nvidia_smi", return_value=sys.executable),
              patch("gpu_telemetry.subprocess.run", side_effect=vendor_result) as native):
            first = gpu.collect_gpu()
            path = Path(td).resolve() / ".research-ultra-workstation" / "gpu-v1.sqlite"
            resolve = Path.resolve

            def extended(value, *args, **kwargs):
                return Path("\\\\?\\" + str(path)) if value == path else resolve(value, *args, **kwargs)

            with patch.object(Path, "resolve", extended):
                second = gpu.collect_gpu()
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(len(native.call_args_list), 2)
            with patch.object(Path, "resolve", return_value=Path("\\\\?\\" + str(path.with_name("other.sqlite")))):
                self.assertFalse(gpu.direct_cache_path(path))

    def test_display_clocks_keep_unsupported_memory_and_reject_duplicate_uuid(self):
        trace = []
        output = f"{WDDM}, 2580, [N/A]\n{TCC}, 2100, 9000\n{TCC}, 2190, 9100\n".encode()
        with patch("gpu_telemetry.subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, b"")):
            sample = gpu.clock_sample(gpu.Smi("nvidia-smi.exe", {}, trace))
        self.assertEqual(sample["state"], "partial")
        self.assertEqual(sample["devices"], {WDDM: {"graphics_mhz": 2580.0, "memory_mhz": None}})
        self.assertIn("clocks.current.graphics", trace[0]["argv"][1])


if __name__ == "__main__":
    unittest.main()
