# 单电脑虚拟仓库实验

四台 VMware 虚拟机组成仓库现场，广州端通过独立 WireGuard 接入。运行路径由本机实验配置指定。另见[本机模拟](simulation.md)与[离线 QEMU 回归](../router/tests/openwrt/README.md)。

## 角色与实际网络

| 角色 | 地址与网卡 | 资源与用途 |
| --- | --- | --- |
| OpenWrt | WAN `192.168.200.50/24`；Office `.10.1/24`；IoT `.20.1/24`；Service `.30.1/24`；WG `10.89.0.2/32` | 官方 OpenWrt 25.12.6；四块 e1000；512MB、1 vCPU |
| service | 唯一网卡 `192.168.30.10/24`，网关 `.30.1` | Debian 13；MQTT、SQLite、看板、SSH；2GB、1 vCPU |
| iot | 唯一网卡 DHCP 预约 `192.168.20.100/24`，网关 `.20.1` | 每 5 秒模拟一组温湿度；512MB、1 vCPU |
| office | 唯一网卡 DHCP 预约 `192.168.10.100/24`，网关 `.10.1` | XFCE、Firefox ESR、中文字体；1.5GB、1 vCPU |
| 广州 | 独立 `wg-warehouse`：`10.89.0.1/32`，UDP 51830 | 仅维护指定服务机；保留既有 wg0 与业务 |

三个内网分别使用 `wh-office`、`wh-iot`、`wh-service` LAN Segment。路由器 WAN 使用既有 VMnet8。Windows VMnet8 为 `192.168.200.254/24`，NAT 网关为 `192.168.200.1`。

广州使用独立 peer 与服务机 `/32` 路由。运维端防火墙放行 `0.0.0.0/0 → UDP 51830`，见 `evidence/firewall-rule-applied.jpg`。HTTP、SSH 仍经过身份验证的 WireGuard 隧道。

## 权限与实测结果

| 来源 → service | TCP 22 | TCP 1883 | TCP 8080 | 验收结果 |
| --- | --- | --- | --- | --- |
| Office | 拒绝 | 拒绝 | 允许 | 已通过 |
| IoT | 拒绝 | 允许 | 拒绝 | 已通过 |
| 广州 `10.89.0.1` | 允许，实际公钥登录 | 拒绝 | 允许，数据新鲜 | 已通过 |
| 宿主 VMnet8 → OpenWrt WAN | 拒绝 | 拒绝 | 拒绝 | 已通过，临时路由已清理 |

检查拒绝规则时，核对源地址、唯一网卡、目标监听、fw4 规则和拒绝计数增量。IoT 身份采集还需核对跨区发布与看板序号推进。

以下为 2026-11-19 的 v0.3 网络基线验收记录；原始报告的时间和版本独立保留：

| 验收 | 结果 | 证据 |
| --- | --- | --- |
| 本地访问矩阵 | 13 项通过 | `evidence/virtual-matrix.json` |
| IoT 身份发布、Office/IoT 双向隔离与清理 | 通过 | `evidence/virtual-paths.json` |
| 本地停 Broker | 保持 28.27 秒；网页可达，服务断开与数据过期可区分；恢复通过 | `evidence/virtual-broker-stop-local.json` |
| 本地断 WAN | 保持 28.22 秒；现场采样继续；恢复通过 | `evidence/virtual-wan-disconnect-local.json` |
| 广州独立 WG 路由、唯一 peer、HTTP、SSH、MQTT 拒绝及保护基线 | 13 项通过，既有保护基线不变 | `evidence/virtual-remote.json` |
| 带广州观测的断 WAN | 至少 25 秒；本地网页与序号继续、广州网页中断；本地/WAN/广州 HTTP 与握手恢复通过 | `evidence/virtual-wan-disconnect.json` |
| 带广州观测的停 Broker | 至少 25 秒；广州 HTTP 与握手保持、实际 SSH 身份核验通过，Broker 断开且数据过期；本地与广州恢复在线 | `evidence/virtual-broker-stop.json` |
| 宿主 WAN 直入 | 9 项通过；22/1883/8080 拒绝计数分别增加 3/2/2，临时 /32 路由已删除并复核 | `evidence/virtual-wan-policy.json` |

2026-11-19 管理员完成 VMnet8 宿主经 OpenWrt WAN 的直入验收。汇总文件 `evidence/virtual-verification.json` 分别保存 `last_acceptance` 与 `live_health`。

故障脚本先要求现场服务明确报告 `scene=legacy`、无本机实例标记、入库正常且有启动号和接收时间。缺字段的旧镜像需先核对兼容性。断 WAN 期间要覆盖窗口两端，同次启动内序号、接收时间都要推进。恢复阶段单独核对每轮新证据。汇总时，缺少或损坏的历史文件只影响对应项目，现场、宿主和历史分别显示。

## 日常启动与查看

在项目根目录打开普通 PowerShell，使用已有磁盘启动虚拟机。

```powershell
python -B 'virtualization\control.py' status
python -B 'virtualization\control.py' start --wait
```

`start` 只启动尚未运行的本项目 VM，使用 `nogui`。`--wait` 等待现场和广州业务观测就绪，默认预算为 600 秒，可用 `--timeout 600` 明确指定。单 vCPU/WHP 环境曾观测到约 6 分钟的 service 启动过程。非正数超时和 `stop --wait` 会在任何 VM 操作前拒绝。等待就绪后，用普通、非管理员 VMware 打开已运行的 Office 配置：

```text
<runtime_dir>\vms\office\office.vmx
```

`runtime_dir` 取自[本机配置](operations.md)。在 Office Firefox 打开 `http://192.168.30.10:8080`。看板标注模拟数据，采样周期 5 秒，20 秒无有效数据会过期。运维总览区分网络、消息、采样和入库状态；网络快照来自现场与广州的独立只读观测，超过 35 秒显示未知。

```powershell
python -B 'virtualization\release.py' status
python -B 'virtualization\install_observers.py' status
python -B 'virtualization\collect_status.py'
```

`release status` 通过独立只读程序核对实际镜像和 API 版本。观测器 `status` 同时检查两侧定时器、最近一轮执行时间及各阶段结果。总记录将历史验收与当前健康分开。发布、应用回滚和数据库备份分别按[版本发布与回退](versioning.md)执行。

实验结束可有序关闭四台实验 VM：

```powershell
python -B 'virtualization\control.py' stop
```

本机通过 COM1 命名管道维护 VM。检查和故障注入应顺序运行。

## 复测命令

以下命令会覆盖指定证据文件；先确认四台 VM 正常运行，再逐条执行。

```powershell
python -B 'virtualization\check_matrix.py' --phase baseline --require-fresh --output 'evidence\virtual-matrix.json'
python -B 'virtualization\check_paths.py' --phase all --output 'evidence\virtual-paths.json'
python -B 'virtualization\verify_remote.py'
```

故障入口会实际关闭实验 WAN 或停止 Broker，结束时尝试恢复并验证。两项不要同时运行；确认前一项 `restoration.verified` 为 `true` 后再继续。

```powershell
python -B 'virtualization\check_faults.py' --phase wan-disconnect --guangzhou --hold-seconds 27 --output 'evidence\virtual-wan-disconnect.json'
python -B 'virtualization\check_faults.py' --phase broker-stop --guangzhou --hold-seconds 27 --output 'evidence\virtual-broker-stop.json'
```

加上 `--guangzhou` 可同时观察远程路径，停 Broker 时还会核对 SSH 登录身份。

WAN 直入验收会添加临时路由。请在管理员 PowerShell 运行以下命令。

```powershell
python -B 'virtualization\check_wan.py' --output 'evidence\virtual-wan-policy.json'
```

该入口拒绝覆盖已有目标路由，临时增加 ActiveStore `192.168.30.10/32 via 192.168.200.50`，绑定源地址 `.200.254` 探测三个指定端口，最后按自身完整身份删除并复核。权限不足返回 `needs_admin`。

本机演示见[演示手册](demo-runbook.md)。试用 IoT 上报规则时，按[远程变更演练](firewall-trial.md)分别观察配置回退和采样恢复。

## 维护现有环境

使用 `virtualization/apply_virtual_router.py --wireguard` 前，在 Git 忽略的 `.secrets/virtual-lab/guangzhou-wg-endpoint.txt` 中单独写一行广州 WireGuard 端点的公网 IPv4 地址，不附端口。未加 `--wireguard` 时无需此文件。

首次安装的实现集中在 `virtualization/bootstrap/`，入口为 `python -m virtualization.bootstrap.<名称>`：

| 阶段 | 模块，按执行顺序 | 前置条件 |
| --- | --- | --- |
| 创建 | `create_router` → `create_guest_disks` → `create_guests` | VMware、三个命名 LAN Segment、锁定镜像及本机配置已就绪；不覆盖既有文件 |
| 预装 | `install_router_packages` → `provision_staging_guests` → `stage_service_application` | 三台 Debian 仍在 VMnet8 临时网段；没有正式发布记录 |
| 隔离 | `finalize_isolated_network` | 已完成预装；保留活动磁盘和快照，仅切换指定网卡字段 |

各命令的 `--help` 在读取机器配置或执行操作前退出。旧 `prepare_*`、`bootstrap_router.py`、`provision_guests.py`、`deploy_service.py` 和 `switch_to_isolated.py` 仅保留兼容入口。预装命令检测到已有发布或隔离网卡时拒绝，日常更新使用 `release.py`。

三台 Debian 切网前已建立 `warehouse-staging-ready-20261119` 快照。恢复该快照会回到预装阶段。

官方镜像地址与校验值在运行目录 `images\official-checksums.json`。预装使用的 `.200.60/.61/.62` 临时连接已去掉，OpenWrt 原 feed 已恢复。早期 NAT 故障经重启原 NAT 服务后恢复。

本项目 VM 使用 1 vCPU。模拟凭据保存在私密文件中，避免写入命令行或演示材料。

避免用管理员 VMware 接管这些 VM。已关机的 VM 仍可能被 VMware 标签页占用，后台启动会返回“文件正在使用中”；确认该 VM 已关机后，关闭对应标签页，再重试 `start --wait`。若遇到串口拒绝访问，先结束检查，按正常关机流程释放受影响的实验 VM 及标签页。不要删除锁文件、取得所有权或结束整个 VMware 进程。
