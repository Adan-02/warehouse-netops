# 仓库环境监测服务

## 电脑本地演示

从项目根目录运行 `python tools/lab.py simulate`，打开 [本机看板](http://127.0.0.1:18080/)。启动器显式合并 `compose.yaml` 与 `compose.simulation.yaml`。如果已进入本目录，可运行 `python ../tools/lab.py simulate`。其他操作见[模拟指南](../docs/simulation.md)。

`setup.py --demo` 为发布和订阅账号分别生成随机口令，发布器挂载设备凭据。默认目录 `runtime/warehouse-netops-sim/` 已从 Git 与 Docker 构建上下文排除。

模拟发布器与看板分属 `iot` 内部网和 `default` 应用网，只有 Mosquitto 同时接入两侧。项目根目录下的 `python tools/lab.py topology` 核对两个网络的成员和本机端口映射。

## 实例配置

本机模拟绑定回环地址，使用独立的数据卷和观测目录。首次启动时写入实例标识并建表，重启时核对标识和数据库版本。

## MQTT 数据约定

| 项目 | 取值 |
|---|---|
| MQTT 版本 | 3.1.1 或 5 |
| 主题 | `warehouse/cabinet-01/telemetry` |
| 发布账号 | `cabinet-01` |
| 订阅账号 | `warehouse-dashboard` |
| 标称采样间隔 | 5 秒 |
| 上报 retain | `false` |

```json
{"device_id":"cabinet-01","boot_id":"97623fcb32e14bdc9d83585d98e5608f","seq":1,"temperature_c":26.5,"humidity_pct":45.0}
```

`seq` 是设备每次启动后从 1 递增的采样序号，可以在设备重启后重新开始。`temperature_c` 必须为有限数字，JSON 数字最大长度受 4096 字节总消息长度限制。消息按服务端实际收到的时间入库，设备时间不会影响在线状态。错误 JSON、其它设备编号、布尔数字以及 retained 历史回放不会刷新在线时间。

`boot_id` 是每次采集进程或设备启动生成的 32 位小写十六进制标识，重连时沿用。同一设备、启动标识和序号的重复消息不会重复入库或刷新在线时间；同一标识对应不同载荷时拒绝。旧启动会话或乱序消息不会覆盖最新读数。没有 `boot_id` 的旧消息继续接受，状态中 `dedup_available=false`。序号缺口计数表示未接收的采样序号。

`humidity_pct` 表示相对湿度，必须是 0–100 的有限数字，边界 0 和 100 均有效。DHT22 每次上报一组有效温湿度。为读取原温度版数据，服务端接受没有湿度字段的旧消息并保存为 NULL。旧消息和历史记录的湿度在看板显示“未上报”，曲线留下空缺。显式传入 null、布尔值、字符串或越界湿度时，整条消息被忽略，最近有效接收时间保持原值。

设备账号只拥有本设备主题的发布权限。订阅账号只拥有同一主题的读取权限。验证其它主题的拒绝行为时使用 MQTT 5、QoS 1，以便客户端读取 Broker 的拒绝原因。

## 状态与接口

| 接口 | 内容 |
|---|---|
| `GET /` | 中文只读看板 |
| `GET /api/status` | 当前消息服务与采集状态 |
| `GET /api/topology` | 虚拟仓库的来源网段、OpenWrt 入口、服务机与回程网关、各来源允许的端口。固定 `scope=vmware_baseline`、`observed=false` |
| `GET /api/history?limit=120` | 按接收顺序返回最近读数，limit 为 1–240。可成对传入 start/end，超出条数时 `truncated=true` |
| `GET /api/version` | 运行版本、Git 提交、源码摘要和数据库结构版本 |
| `GET /api/health` | Broker、采样、入库，以及适用场景下的两侧网络观测，带来源和观测时间 |
| `GET /api/events?limit=50` | 最近事件，默认 50、最多 200；after_id 支持增序分页 |
| `GET /api/event-changes?after_id=0&limit=200` | 故障开始、恢复和观测中断，含 `stream_id` 和请求位置、页末、最新变化的摘要 |
| `GET /api/history/range?start=…&end=…&resolution=auto` | 最多 7 天的时间桶，返回 min/max/avg/count 与空桶 |
| `GET /api/history/export.csv?start=…&end=…` | 最多 7 天、130,000 条原始记录，流式 CSV 导出 |
| `GET /healthz` | HTTP 进程存活状态，Broker 连接异常时也保留看板供诊断 |

`/api/status` 包括设备、场景、启动号、序号、读数和最近接收时间。`/api/history` 返回可空的 `humidity_pct`，有启动号时也会带上 `boot_id`。时间为带时区的 ISO 8601，网页转换为浏览器当地时间。

- `data_status=awaiting_data` 表示进程正在等待首条有效样本。看板保留上次读数及接收时间。
- 收到并提交有效样本后，以单调时钟计算新鲜度。未满 20 秒为 `online`，到达 20 秒转为 `stale`。重启时已过期的历史仍标为过期。
- MQTT 连接或主题订阅失败时，`status=broker_disconnected`。兼容字段 `broker_connected` 只有在 SUBACK 确认订阅可用后才为 true。`data_status` 同时保留读数新鲜度，便于区分应用服务问题与采集问题。

看板每 2 秒刷新读数，每 5 秒读取健康观测和活动事件，每 10 秒分别更新趋势和最近 6 条事件记录。各请求独立限时，手动刷新或切换范围会取消同类旧请求。活动事件取自 `/api/health` 的 `active_events` 字段，健康观测失败时显示未知，保留上次未关闭的告警提示。

## 运维状态与事件

`storage_state` 初始为 `unknown`。成功提交后为 `healthy`，写入失败时为 `unhealthy`。`/api/status` 还给出最后入库成功和失败时间，以及当前进程的接收、拒绝、重复、冲突、乱序和写入错误计数。MQTT 订阅与数据库写入分别判定，HTTP 存活检查不查询数据库。

服务后台每秒评估一次消息服务不可用、采样过期及存储错误；故障开始和恢复都会生成变化记录。事件保存开始、检测和结束时间，服务重启后未闭合的旧事件以“观测中断”结束。存储暂时不可写时先保留内存状态和结构化日志，恢复后补记；`events_pending_persistence` 与 `event_buffer_lost` 明确反映记录完整性。

`OBSERVATIONS_DIR` 下的 `local.json` 与 `remote.json` 分别接收现场和远程只读观测。每个分量独立显示来源、时间及证据；超过 35 秒或格式不合法时显示未知。应用启动前留下的快照需等待新采集后才重新使用。接口状态、握手时间和 HTTP 可达性分别判断。

## 告警与历史配置

`WAREHOUSE_CONFIG_FILE` 指向只读 JSON 配置，结构见 `config.example.json`。`simulated_demo` 默认温度 18–28 °C、湿度 30–70 %RH，持续越限 30 秒触发告警，连续恢复 30 秒后关闭。温度回差为 1 °C，湿度回差为 3 %RH。自定义阈值使用 `custom`。

只有新样本推进越限与恢复计时。会话切换、序号中断、采样间隔达到 20 秒、断订阅或写入失败会重置待完成的计时。缺湿度时仅重置湿度计时。已触发告警在缺测时保留并显示无法确认恢复。计时使用单调时钟，事件使用服务端接收时间。

时间范围参数必须是带时区的 ISO 8601 时间，查询区间为 `[start, end)`。`resolution=auto` 对最多 24 小时使用 60 秒桶，更长范围使用 300 秒桶；也可显式指定 60 或 300，最多 2,048 桶。空桶和缺失的湿度均值返回 null。CSV 导出使用独立只读连接，不长时间占用采集锁。

原始历史的 `start/end` 成对提供，最长 7 天，最多返回 240 条。省略时返回最近 N 条。看板的 10 分钟视图与 CSV 共用最近一次成功查询的起止时间，随刷新一起更新。

原始读数默认保留 90 天，已关闭事件保留 180 天；活动事件不清理。后台按短事务分批清理，不执行阻塞式 VACUUM。历史数据删除与备份是两个独立动作，备份应使用一致性备份流程。

## 故障演示

暂停、恢复和有限次高温或高湿采样见[模拟指南](../docs/simulation.md)。从项目根目录运行 `python tools/lab.py verify` 在一次性项目中验证隔离、Broker 中断恢复与看板重启。

## 单元验证

安装 `requirements.txt` 后，在本目录执行。

```console
python -m unittest discover -s tests -v
```

覆盖旧表迁移及重复启动、旧消息缺失湿度、湿度边界与非法值、错误上报不刷新新鲜度、精确 20 秒阈值、Broker 断开状态、历史持久化、设备重启序号归零和只读 HTTP 路由。

## 代码入口

`app/main.py` 连接 MQTT 回调和只读 HTTP 路由。`TelemetryService` 是唯一的业务协调入口，保留旧 `TelemetryStore` 导入名；会话更新与读数写入仍在同一事务中，提交成功才更新在线快照。其余模块按具体职责划分：

- `migrations.py` 处理加列、索引及 schema 兼容检查。
- `network_plan.py` 集中维护分区与访问规则，`observations.py` 读取网络快照。
- `templates/index.html` 提供页面结构，静态样式、实时拓扑和趋势交互位于 `static/`，无需前端构建工具。
- `history.py` 处理最近读数、时间桶、原始导出和时间边界。
- `thresholds.py` 只计算保持、触发、恢复或重置，输入包含新鲜度、采样间断、具名计时状态及两个时钟；不访问数据库或线程。
