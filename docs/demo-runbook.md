# 仓库网络与环境监测演示

启动 Docker Desktop，双击项目根目录的 [start-simulation.cmd](../start-simulation.cmd)。看板出现“样本新鲜”后，打开 [交互拓扑](topology.html)。两个页面可用浏览器标签页切换。

## 1　跟踪一条读数

1. 在“采集流程”依次选择采集器、消息服务、校验与入库、浏览器看板。观察设备号、启动号、采样序号和 MQTT 主题。
2. 打开[实时看板](http://127.0.0.1:18080/)，记下“最新上报”下的序号，等下一组温湿度到达。
3. 点“运行观测”中的 MQTT 服务和数据入库，核对订阅状态和最后写入时间。在环境趋势选择一个时间点，查看读数和单位。

## 2　核对来源与权限

在“分区访问”逐项选择来源。办公网通过 8080 查看数据，IoT 网通过 1883 上报。广州端经 WireGuard 访问看板和 SSH，WAN 直接访问三个端口均被拒绝。切换到看板的“分区规划”，核对服务机和回程网关。

本机 Docker 运行模拟采集器、Mosquitto 和看板服务。查看当前接线可在项目根目录执行以下命令。

```powershell
python -B tools/lab.py topology
```

## 3　对比两次故障

在交互拓扑的“故障回放”中选择故障，先把滑块拉到最左，再逐条前进。两次实验使用四台 VMware 虚拟机和广州运维端。

| 观察位置 | 断开 WAN | 停止 MQTT 服务 |
| --- | --- | --- |
| 办公网页 | HTTP 200 | HTTP 200 |
| 消息订阅 | 已订阅 | 订阅中断 |
| 中断期间的序号 | 142 增至 147 | 停在 175 |
| 采样状态 | 持续新鲜 | 第 20.17 秒的观测已过期 |
| 广州网页 | 中断，恢复后读到 148 | 可访问，恢复后读到新会话的第 2 条 |

原始记录为 `evidence/virtual-wan-disconnect.json` 和 `evidence/virtual-broker-stop.json`。在项目根目录运行 `python -B virtualization/collect_status.py --history` 可查六份历史验收的结果。

## 4　查阅实现

| 功能 | 入口 |
| --- | --- |
| 生成模拟读数并发布 | [publish_sensor.py](../tools/publish_sensor.py) 的 `run_publisher` |
| 上报主题和账号读写权限 | [Mosquitto ACL](../server/broker/acl) |
| MQTT 接收与 HTTP 接口 | [main.py](../server/app/main.py) 的 `on_message`、`/api/status` |
| 校验、去重与入库 | [state.py](../server/app/state.py) 的 `parse_packet`、`TelemetryService.ingest` |
| 分区规划与防火墙 | [network_plan.py](../server/app/network_plan.py) 的 `ALLOWED`、[虚拟路由脚本](../router/virtual-router.sh) |
| 温湿度阈值 | [config.example.json](../server/config.example.json) |

启停与恢复操作见[本机模拟说明](simulation.md)。现场核查步骤见[虚拟仓库实验](virtual-lab.md)。
