"""Small, deterministic real payloads used by the offline workstation checks."""

import ctypes as ct
import gzip
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID


def emit(**fields):
    print("RU_EVENT " + json.dumps({"v": 1, **fields}), flush=True)


def train(targets, on_step):
    weight = 0.
    for step, target in enumerate(targets, 1):
        residual = weight - target
        loss = residual**2
        weight -= .25 * 2 * residual
        on_step(step, loss, weight)
    return weight


def record_training(steps, control):
    from training_telemetry import TrainingRecorder

    recorder = TrainingRecorder(rank=0)
    task = os.environ["RU_TASK_ID"]
    events = os.environ["RU_TASK_EVENTS"]

    def await_release(name):
        while not (control / name).is_file():
            time.sleep(.02)

    # For each held-out item, class 0 has score zero and its correct class 1 has score weight minus its threshold.
    thresholds = tuple(rank * (rank + 1) / 4 for rank in range(1, steps + 1))
    with (control / "emissions.jsonl").open("x", encoding="ascii") as log:
        def on_step(step, loss, weight):
            await_release(str(step))
            at = {"monotonic_ns": time.monotonic_ns(), "utc_ns": time.time_ns()}
            recorder.record(step, total=steps, phase="training", split="train",
                            metrics={"loss": (loss, "squared error"), "learning_rate": (.25, "ratio")})
            top1 = sum(weight >= threshold for threshold in thresholds) / steps
            recorder.record(step, total=steps, phase="validation", split="validation", metrics={"top1": (top1, "ratio")})
            log.write(json.dumps({"task": task, "pid": os.getpid(), "event_file": events, "step": step, **at}) + "\n")
            log.flush()

        # These deterministic targets give residual -step and loss step**2 at each update.
        weight = train((step * (step + 3) / 4 for step in range(1, steps + 1)), on_step)
        await_release("finish")
    return weight


def interval(control, start, stop, **metrics):
    name = os.environ["RU_TASK_ID"]
    data = {"task": name, "attempt": os.environ["RU_TASK_ATTEMPT"], "pid": os.getpid(),
            "start_ns": start, "stop_ns": stop, **metrics}
    (control / f"{name}.interval.json").write_text(json.dumps(data), encoding="ascii")


def cpu_compress(target, source, control, *until):
    data = Path(source).read_bytes()
    control = Path(control)
    start, cpu_start = time.monotonic_ns(), time.process_time_ns()
    end = start + 14_000_000_000
    rounds = 0
    marker = control / until[0] if until else None
    while True:
        packed = gzip.compress(data, mtime=0)
        rounds += 1
        if rounds == 1:
            (control / f'{os.environ["RU_TASK_ID"]}.started').touch()
        if (marker is None or marker.is_file()) and time.process_time_ns() - cpu_start >= 1_000_000:
            break
        if time.monotonic_ns() >= end:
            raise TimeoutError("CPU work interval did not complete" if marker is None else f"work interval did not reach {marker.name}")
    stop, cpu_ns = time.monotonic_ns(), time.process_time_ns() - cpu_start
    target.write_bytes(packed)
    interval(control, start, stop, cpu_ns=cpu_ns, compressions=rounds)


def gpu_memset(target, control=None, wait_for_cpu=False):
    cuda = ct.WinDLL("nvcuda.dll") if sys.platform == "win32" else ct.CDLL("libcuda.so.1")

    def call(name, *args):
        code = getattr(cuda, name)(*args)
        if code:
            raise RuntimeError(f"{name}: CUDA driver result {code}")

    call("cuInit", 0)
    gpu, ctx, ptr = ct.c_int(), ct.c_void_p(), ct.c_uint64()
    call("cuDeviceGet", ct.byref(gpu), 0)
    device_uuid = (ct.c_ubyte * 16)()
    call("cuDeviceGetUuid", ct.byref(device_uuid), gpu)
    call("cuDevicePrimaryCtxRetain", ct.byref(ctx), gpu)
    try:
        call("cuCtxSetCurrent", ctx)
        table = (ct.c_uint32 * 1024)()
        call("cuMemAlloc_v2", ct.byref(ptr), ct.c_size_t(ct.sizeof(table)))
        try:
            if wait_for_cpu:
                deadline = time.monotonic() + 12
                while not (control / "cpu.started").is_file():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("CPU did not begin actual compression")
                    time.sleep(.01)
            start = time.monotonic_ns()
            for _ in range(32):
                call("cuMemsetD32_v2", ptr, 137, ct.c_size_t(len(table)))
            call("cuMemcpyDtoH_v2", table, ptr, ct.c_size_t(ct.sizeof(table)))
            call("cuCtxSynchronize")
            stop = time.monotonic_ns()
            target.write_text(str(sum(table)), encoding="ascii")
            if control is not None:
                interval(control, start, stop, gpu_uuid=f"gpu-{UUID(bytes=bytes(device_uuid))}", synchronized=True)
        finally:
            call("cuMemFree_v2", ptr)
    finally:
        call("cuDevicePrimaryCtxRelease", gpu)


def main(argv):
    op, target, *params = argv
    out = Path(target)
    if op == "total":
        values = [int(x) for x in Path(params[0]).read_text().split()]
        emit(phase="read", progress={"done": len(values), "unit": "observations"})
        time.sleep(float(params[1]))
        emit(phase="reduce", progress={"done": 1, "total": 1, "unit": "sum"}, metrics={"observations": len(values)})
        out.write_text(str(sum(x * x for x in values)), encoding="ascii")
    elif op == "zip":
        data = Path(params[0]).read_bytes()
        time.sleep(float(params[1]))
        out.write_bytes(gzip.compress(data, mtime=0))
    elif op == "scale":
        out.write_text(str(2 * int(Path(params[0]).read_text())), encoding="ascii")
    elif op == "train":
        def on_step(step, loss, _weight):
            emit(phase="train", progress={"done": step, "total": 4, "unit": "epoch"},
                 metrics={"epoch": step, "step": step, "loss": loss, "learning_rate": .25})
            time.sleep(float(params[0]))
        out.write_text(str(train((3,) * 4, on_step)), encoding="ascii")
    elif op == "training":
        out.write_text(str(record_training(int(params[0]), Path(params[1]))), encoding="ascii")
    elif op == "crash":
        out.write_text("1", encoding="ascii")
        return 7
    elif op == "child":
        subprocess.Popen([sys.executable, "-B", __file__, "late", target], stdin=subprocess.DEVNULL)
        if params:
            time.sleep(float(params[0]))
        if len(params) > 1:
            return int(params[1])
    elif op == "late":
        time.sleep(1.6)
        out.write_text("escaped", encoding="ascii")
    elif op == "gpu":
        gpu_memset(out, Path(params[0]) if params else None, len(params) == 2 and params[1] == "overlap")
    elif op == "cpu-compress":
        cpu_compress(out, *params)
    elif op == "env":
        out.write_text(str(sorted(k for k in os.environ if k.startswith("PIXEL_"))), encoding="ascii")
    elif op == "barrier":
        emit(phase="processing", progress={"done": 3, "total": 8, "unit": "records"},
             metrics={"throughput": {"value": 4.5, "unit": "records/s"}})
        while not Path("release").is_file():
            time.sleep(.04)
        out.write_text("released", encoding="ascii")
    else:
        raise ValueError(op)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
