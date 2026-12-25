# 小型仓库网络分区与远程运维

## 毕业设计题目

《基于 OpenWrt 的小型仓库网络分区与远程运维系统设计与实现》

## 企业场景

一家小企业的仓库没有驻场网管。仓管白天在现场办公，温湿度终端持续采集机柜附近环境，总部网管通过远程隧道检查现场服务。办公设备、IoT 设备和服务主机共用路由器，按所需通信划分权限。外网中断时，现场采集和查看持续运行。

温湿度采集贯穿网络规划、远程接入、故障定位和恢复复测。

## 本机拓扑与看板

日常使用[本机模拟](docs/simulation.md)。采集器接入内部网络 `iot`，看板接入应用网络 `default`，消息服务连接两侧。与宿主机通信的端口只绑定回环地址。验收在临时项目里分别核对 Docker 接线、TCP 连接、MQTT 授权与最后入库结果。[Compose 网络参考](https://docs.docker.com/reference/compose-file/networks/)

看板将规划与观测分开。分区、网关、服务端口和访问规则由 [network_plan.py](server/app/network_plan.py) 集中维护，模板测试核对两份 OpenWrt 脚本的静态放行项。运行视图按节点展示各自的观测时间、来源和证据，过期时明确显示未知。设计参考 [NetBox 区分目标状态与运行状态的原则](https://netboxlabs.com/docs/netbox/introduction/)和 [Grafana 的节点详情交互](https://grafana.com/docs/grafana/latest/visualizations/panels-visualizations/visualizations/node-graph/)。

## VMware 虚拟仓库基线

[虚拟仓库](docs/virtual-lab.md)由四台 VMware 虚拟机组成，分别承担办公、IoT、服务区和路由器角色。IoT 虚拟机生成温湿度，广州服务器通过 WireGuard 远程运维。[查看交互拓扑](docs/topology.html)

[离线 OpenWrt 回归](router/tests/openwrt/README.md)使用 QEMU 运行路由器和终端。五机模式由办公、IoT、WAN 三个来源和服务端对照共同验证转发，按路径核对过滤前后的内核计数。切换规则期间的越权连接也会导致失败。`vpn` 模式在同一 WAN 端交替测试直连和临时 WireGuard 隧道，并检查停用 WAN 和恢复后的权限。

```mermaid
flowchart LR
  Router[OpenWrt x86 虚拟路由器] -->|主动建立 WireGuard · UDP 51830| Admin[广州远程运维端]
  Admin -->|经隧道访问看板与 SSH| Router
  Office[办公虚拟机\n192.168.10.100] -->|wh-office| Router
  ESP[IoT 模拟发布器\n192.168.20.100] -->|wh-iot| Router
  Router -->|wh-service| Server[服务虚拟机 192.168.30.10\nDocker + Mosquitto + SQLite + 看板]
```

| 分区 | 地址 | 对服务主机的权限 |
| --- | --- | --- |
| 办公网 | 192.168.10.0/24 | TCP 8080 看板 |
| IoT 网 | 192.168.20.0/24 | TCP 1883 MQTT |
| 服务区 | 192.168.30.0/24，主机 .10 | 有线接入，承担可信维护 |
| VMware WAN | 192.168.200.0/24，路由器 .50，既有 NAT 网关 .1 | 未建隧道不得直达服务 |
| 广州独立 WireGuard | 10.89.0.1/32，路由器 10.89.0.2/32 | 服务主机 TCP 8080、22 |

MQTT 设备账号发布自己的主题，看板账号订阅该主题。服务主机提供 SSH。广州端为服务主机和路由器 peer 配置 /32 路由。

切换到[无线台架](router/README.md)时，将两个客户端网络分别迁移到办公和 IoT SSID，用 ESP32 + DHT22 替换模拟发布器。台架使用 WAN `172.31.250.0/24` 和 VPN `10.66.66.0/24`。

## 温湿度采集契约

默认硬件为 ESP32 DevKit / WROOM32 与 DHT22，数据脚 GPIO4，3.3 V 供电，裸传感器数据脚使用合适上拉电阻，模块按其标识接线。每 5 秒读取一组有效温湿度。

主题为 `warehouse/cabinet-01/telemetry`。

```json
{"device_id":"cabinet-01","boot_id":"5a5beefb91244a12a3a938bd29dab834","seq":1,"temperature_c":24.5,"humidity_pct":48.2}
```

- `seq` 为每次启动后的有效采样序号。
- `boot_id` 为每次启动生成的 32 位小写十六进制标识，重连保持不变；去重键为设备、启动标识和序号，旧消息继续兼容。
- 温度为有限数字，湿度为有限数字且在 0–100 之间。
- 新固件成对上报。服务端兼容旧温度消息，缺失湿度记为 null 并显示“未上报”。
- 已提供但无效的湿度会导致整条消息被忽略，不更新在线时间。
- 服务端按最近一次有效接收时间判断新鲜度，20 秒无新数据时看板显示“采样过期”。MQTT 订阅状态独立显示。

## 分阶段验证

1. 用本地发布器或 MQTTX 发送温湿度，核对 MQTT 消息、数据库记录和看板读数。
2. 在 Wokwi 中调节 DHT22 滑块，核对 ESP32 的采集结果。
3. 在路由器上验证分区和 VPN 访问矩阵，接入 ESP32 后复测。
4. 拔掉 WAN，记录现场持续采集、远程中断和重连耗时。
5. 保持 VPN、停止 Broker，用握手、SSH、容器状态和数据接收时间定位故障，再恢复服务。

## 交付与记录

提交拓扑、地址和访问权限表、路由器配置、服务端与固件源码、复现说明及故障报告。`evidence/` 保存虚拟仓库的网络验收记录。
