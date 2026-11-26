# GPU 遥测：根因、口径与诊断

## 原因：驱动调用尚未走到 CSV

观察系统：Windows WDDM、RTX 4090 48 GB、Driver 621.24、CUDA UMD 13.5。同一个系统 `nvidia-smi.exe`，相同只读参数，继承普通环境的命令成功；0.1.17 的 Python 调度器和 Bun 控制中心给驱动工具裁剪环境，二者均收到 **退出码 255**，stdout 为 `Failed to initialize NVML: Unknown Error`，stderr 为空。在失败的 Windows 环境子集里只加 `PROGRAMFILES` 就恢复；只加用户目录或会话／处理器变量未恢复。证据定位到本机驱动堆栈的环境前置条件；未反汇编驱动，不外推它在所有版本上如何内部定位组件。

作为反证，在相同裁剪对照下用绝对路径直接加载系统 `nvml.dll`，两臂 `nvmlInit_v2()` 都返回 0。故本机已证实的是 **`nvidia-smi.exe` 路径**的环境依赖，而不是「任何进程调用 NVML 都必须设置该变量」。

| 只读观测 | 真实样本 |
| --- | --- |
| `--query-gpu=uuid,index,... --format=csv,noheader,nounits` | WDDM；99%；used 9461 / total 49140 MiB；free 39158 MiB；约 46°C、344 W / 450 W；P0 |
| `--query-compute-apps=gpu_uuid,pid,used_gpu_memory --format=csv,noheader,nounits` | 多个有效 UUID/PID 行，匹配现有训练；每进程显存为 `[N/A]` |
| NVIDIA NVML 读取对照 | 系统 DLL 可初始化；可见同一设备与训练 PID；进程显存字段为 `NVML_VALUE_NOT_AVAILABLE`；旧 memory API 的 used 口径与 CLI 不等同 |

因此本次丢失的整卡信息不是 WDDM 不可读，也不是 `[N/A]` 把有效行吃掉。WDDM 下按进程显存不可用是**第二个独立现象**：本机 `nvidia-smi --help-query-compute-apps` 说明 Windows KMD 管理其内存。保留 PID，把该字段显示为 `N/A`，不填 0。整卡 `memory.used` 与 `memory.free` 分开读取；不按 `total - free` 猜已用量。

## 采集、共享与准入

- 三方使用同一个 `gpu_telemetry.py`：已验证发行版的 CLI、调度器和 OMP 控制中心。OMP 原生 Job tree 是会话/作业状态，不是整机 GPU 来源。程序优先找系统 NVIDIA 二进制；按绝对路径直接运行，不经过 shell。不扩大科研进程的环境白名单、不传 Pixel 等凭据。遥测专用环境在 Windows 保留系统目录，包括 `ProgramFiles`。
- `--query-gpu` 和 `--query-compute-apps` 分开执行；用稳定物理 UUID 联结，索引仅作显示及当前设备 lease。字段指示 `ok`、`unsupported`、`unavailable` 或 `invalid`。已识别的旧驱动可选列错误会对较窄列重试；`nounits` 的 MiB/W/% 口径固定，不对有歧义的单位或局部失败猜测。PID 有效不依赖每进程显存有效。坏行、未匹配身份、异常退出、超时或部分进程名单不能用于证明设备为空。
- 每个样本有 ID、开始时间、来源、分查询出入状态和时长。同一用户、同一主机/Windows 会话、同一二进制和采集环境共享本地缓存，合并并行读取，但采集时间不会由消费方刷新。缓存仅供观察和初筛，最多复用 2 秒；GPU 任务准备输入后、持有预约时重新探测，拒绝已达 4 秒或证据变化的样本。面板显示当前样本 ID 和陈旧状态，调度观察另给所用样本 ID。原有每用户工作站监督者和 runner lease 不变；旧版／其他安装的独立 runner 与非协作进程不由该缓存互斥。
- 只有成功、完整、未过期的进程名单才区分「无计算进程」和「有计算进程」。0.1.17 的 fail-closed 不放宽。未知或过期不放行；确认显示外部负载时也不放行；无关 CPU 工作照常推进。采样是瞬时观测，不是对不协作进程的硬件互斥。这里不启动、不结束、不改动观察到的进程。

## 运行

从同一发行版的安装根执行（启动参数与手册一致）：

```powershell
python -B research_ultra.py tasks resources
python -B research_ultra.py tasks resources --gpu-diagnostics
```

第一条保留标准 `gpus` 映射，另带 `gpu_sample`、逐字段状态与 PID 列表；第二条绕过缓存，附每次实际 argv、stdout、stderr、退出状态及耗时，只用于本机诊断（传出前脱敏）。OMP 里用 `/research work` 或 Alt+X 后 Alt+4；见物理设备卡片、样本年龄、占用与 PID。无依赖、无守护进程，不改变模型层、缓存策略或原生完成事件。从另一个版本回滚时旧实现不会读新缓存。

## 技术取舍

选官方 [nvidia-smi 查询接口](https://docs.nvidia.com/deploy/nvidia-smi/)，在已有驱动上无需部署依赖；共享和限频解决重复进程采样。[NVML](https://docs.nvidia.com/deploy/nvml-api/) 是有价值的直接接口，但 ABI 绑定、初始化和超时隔离成本更高，且 WDDM 的进程显存空值仍存在。微软 [VidSch/VidMm](https://devblogs.microsoft.com/directx/gpus-in-the-task-manager/) 说明 Windows 性能计数器与 NVIDIA 的进程显存、利用率不是同一口径；没有经验证的 LUID→物理 UUID 映射时，不把 PDH 实例拼成 NVIDIA 进程名单。[DXGI QueryVideoMemoryInfo](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_4/nf-dxgi1_4-idxgiadapter3-queryvideomemoryinfo) 是调用进程的预算/使用量，不是他进程 CUDA roster。TCC 和旧列能力按公开契约和无 GPU 的回归验证，不冒称有 TCC 实机；也不把非 NVIDIA 或非物理 MIG/MPS 标识当作可调度的 NVIDIA 物理卡。

## 0.1.18 实测验收

在既有训练负载下运行 `python -B tests/verify_control_center.py --gpu-pid 3040 --screens <目录>`（Windows ConPTY，独立安装与回环模型）。原生只读查询、安装版 CLI 和调度判据在 **348.94 ms** 的核验窗口匹配同一物理 UUID。CLI 与屏幕实际共享样本 `18ebae7e861e7938`；同一不可变样本经调度器的真实 `admission_devices`/`Supply` 判据，拒绝启动。两路 nvidia-smi 子查询耗时 55.43 ms、43.96 ms；这些是单个样本，不是总体性能分位数。

| 项目 | 独立原生 SMI | 同 ID 的 RU CLI／Work 样本 |
| --- | ---: | ---: |
| 整卡利用率 | 99% | 99% |
| 已用／总显存（MiB） | 9461 / 49140 | 9461 / 49140 |
| 可用显存（MiB） | 39158 | 39158 |
| 温度 | 45.62 °C | 46.30 °C |
| 板卡功耗 | 344.54 W | 343.89 W |
| 训练 PID 3040 的显存 | `[N/A]` | `null`／`VRAM N/A` |

两次原生查询不在同一时刻；不把功耗/温度小差异当投影错。真实已有负载同时有高利用率和外部 PID，**不能**只据此验名单拒绝门；独立的 0%／外部 PID、未知/超时／空名单、截断/UUID 漂移、样本过期和派发前失效反例分别通过。控制中心空闲浏览产生零 provider 请求，提示／工具／journal 指纹一致；CPU 验收波次仍只触发一个原生回环唤醒。没有新启 CUDA 工作负载，没有跨越用户或驱动声称实机保证。
