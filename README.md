# Warehouse Netops

基于 OpenWrt 的小型仓库网络分区与远程运维系统。办公终端查温湿度，IoT 设备上报采样，网管通过 WireGuard 维护服务。

[打开交互拓扑](docs/topology.html) · [查看实时看板](http://127.0.0.1:18080/) · [演示步骤](docs/demo-runbook.md)

## 本机运行

需要 Python 3.11+ 和带 Compose v2 的 Docker。Windows 启动 Docker Desktop 后双击 [start-simulation.cmd](start-simulation.cmd)，也可以在项目根目录运行以下命令。

```sh
python tools/lab.py simulate --open
```

启动器核对同一次采集会话的两条发布记录和入库读数，再打开[本机看板](http://127.0.0.1:18080/)。每 5 秒生成一组温湿度。关闭终端后采集继续，首次构建需要下载镜像和依赖。

```mermaid
flowchart LR
    device["模拟采集器"] -->|"iot 内部网络 · 发布"| broker["Mosquitto"]
    broker -->|"default 网络 · 订阅"| app["看板与 SQLite"]
    browser["本机浏览器"] -->|"127.0.0.1:18080"| app
```

| 操作 | 项目根目录命令 |
| --- | --- |
| 只读核对网络端点、接线与回环端口 | `python tools/lab.py topology` |
| 查看最新样本、启动号、计数和组件状态 | `python tools/lab.py status` |
| 独立验收权限、隔离、故障与恢复 | `python tools/lab.py verify` |
| 停止模拟，保留历史和凭据 | `python tools/lab.py down` |

`verify` 可单独运行。它创建一次性项目，使用独立的端口和数据卷，在临时实例上停启消息服务和看板。结果保存到 `../tmp/warehouse-netops/evidence/local/`，完成后清理本次资源。暂停采集、制造高温与观察恢复见[模拟指南](docs/simulation.md)。

## 运行观测与分区规划

**运行观测**显示采样、MQTT 订阅和入库。选择节点可查依据、来源、时间与排查建议。接入现场观测器的版本还会显示 WAN、两端隧道和远端 HTTP。活动告警与最近 6 条事件分开显示。趋势支持 10 分钟原始采样、24 小时和 7 天分时统计，CSV 导出所选时段的原始记录。

**分区规划**按流量来源展示 OpenWrt 入口、服务机 `192.168.30.10` 的回程网关和端口权限。办公区与 IoT 区相互隔离。

| 来源 | 看板 8080 | MQTT 1883 | SSH 22 |
| --- | --- | --- | --- |
| 办公区 | 允许 | 拒绝 | 拒绝 |
| IoT 区 | 拒绝 | 允许 | 拒绝 |
| 指定 WireGuard 运维端 | 允许 | 拒绝 | 允许 |
| WAN 直连 | 拒绝 | 拒绝 | 拒绝 |

[分区定义](server/app/network_plan.py)供看板、`GET /api/topology` 与验收工具共用。实时数据见 `GET /api/status` 和 `GET /api/health`。

要验证上表，可运行 `python tools/check_openwrt.py vpn --prepare`。首次准备可能联网获取公开依赖，随后在[五台隔离的 OpenWrt 来宾](router/tests/openwrt/README.md)上验证直连、WireGuard、断 WAN 和恢复。

## 数据与环境

本机项目 `warehouse-netops-sim` 使用 `127.0.0.1` 的 HTTP 18080 和 MQTT 11883。配置在 `server/runtime/warehouse-netops-sim/`，重复启动保留凭据和数据。

设备向 `warehouse/cabinet-01/telemetry` 发布。每次启动生成 `boot_id`，同一会话内的重复消息不会刷新在线时间。旧消息缺湿度时显示“未上报”。

```json
{"device_id":"cabinet-01","boot_id":"5a5beefb91244a12a3a938bd29dab834","seq":1,"temperature_c":24.5,"humidity_pct":48.2}
```

## 按任务查阅

| 场景 | 文档 |
| --- | --- |
| 项目概览 | [网络拓扑](docs/topology.html) · [项目设计](PROJECT.md) · [演示步骤](docs/demo-runbook.md) |
| 采集与诊断 | [本机模拟](docs/simulation.md) · [数据、阈值与 API](server/README.md) · [观测与通知](ops/README.md) |
| 虚拟现场 | [网络部署与验收](docs/virtual-lab.md) · [运维手册](docs/operations.md) |
| 部署与恢复 | [发布、回滚与备份](docs/versioning.md) · [OpenWrt](router/README.md) · [台架验收](docs/acceptance.md) |
| 硬件与仿真 | [ESP32 固件](firmware/README.md) · [Wokwi 电路](firmware/WOKWI.md) |

## 开发验证

在项目根目录执行。安装 Node.js 后可同时运行看板交互测试。现场配置、私钥、数据库、VM 磁盘、备份与未脱敏的本地报告留在本机。

```sh
python -m pip install -r server/requirements.txt
cd server
python -m unittest discover -s tests
cd ..
python -m unittest discover -s tools/tests
python -m unittest discover -s ops/tests
node --test server/tests/test_dashboard.js
```
