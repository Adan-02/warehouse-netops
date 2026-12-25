# 在一台电脑上模拟仓库温湿度监测

## 第一次看数据

启动 Docker Desktop，双击 [start-simulation.cmd](../start-simulation.cmd)，或在项目根目录运行 `python tools/lab.py simulate --open`。第一次构建需要下载镜像和依赖。已启动的同版服务可直接打开[本机模拟看板](http://127.0.0.1:18080/)。更新代码后重新运行 `simulate`，原项目的凭据和历史卷会保留，更新过程中服务会短暂重建。

1. 确认顶部标注“本机模拟”。最新上报的序号约每 5 秒变化一次。启动器会核对模拟器发布日志、同一 `boot_id`、递增序号和入库时间。
2. 在“运行观测”中选择采集、MQTT 或入库节点，查看数据来源和时间。MQTT 节点还会显示容器内端口和本机连接端口。
3. 切到“分区规划”，选择办公区、IoT、远程运维或 WAN，核对 OpenWrt 入口地址、服务机回程网关和三个端口的预期权限。
4. 在“环境趋势”里用鼠标、触屏或左右方向键查看时间点。10 分钟图在缺样或换会话时断开，长时段显示均值和极值范围。CSV 使用当前图表的起止时间，导出原始读数。

## 两张本机网络

```text
模拟采集器 ── iot 内部网 ── Mosquitto ── default 应用网 ── 看板与 SQLite
                        127.0.0.1:11883              127.0.0.1:18080
```

模拟采集器每 5 秒发布一组温湿度。Mosquitto 连接两张网络，设备和看板分别使用发布账号与订阅账号。分区策略可用 [OpenWrt 离线回归](../router/tests/openwrt/README.md)复核。

升级时 `simulate` 会比对挂载的采集脚本、消息服务启动脚本和权限表、看板配置。只改其中一项会重建对应服务。旧版单网可直接升级。如果发现陌生接线或端点，先查清归属再继续。

| 操作 | 项目根目录命令 | 预期结果 |
| --- | --- | --- |
| 核对接线 | `python tools/lab.py topology` | 核对网络身份、内部属性、所有端点和回环端口 |
| 看容器 | `python tools/lab.py ps` | 持续模式下有 broker、dashboard、simulator |
| 看最新数据 | `python tools/lab.py status` | `scene` 应为 `local-demo`，还可见时间、序号与进程计数 |
| 暂停上报 | `python tools/lab.py pause` | 仅停止持续采集，20 秒无有效样本后显示采样过期 |
| 恢复上报 | `python tools/lab.py resume` | 重启采集器会产生新的启动号，序号从 1 重新计数 |
| 结束模拟 | `python tools/lab.py down` | 保留历史和凭据。下次用 `simulate` 启动 |

## 观察高温和恢复

以下可选演示会在当前模拟项目中留下样本和事件。只想验证程序时直接使用下节的 `verify`。关闭浏览器或终端不会停止持续采集。

```powershell
python tools/lab.py pause
python tools/lab.py demo --scenario high-temperature --count 8
python tools/lab.py demo --scenario recovery --count 8
python tools/lab.py resume
```

每组默认间隔 5 秒，8 条覆盖约 35 秒。高温组为 32 °C，恢复组为 24 °C、48 %RH。高湿可改用 `high-humidity`，正常组用 `normal`。本机演示阈值要求连续越限和连续恢复各 30 秒。每条新样本推进计时。缺样时未完成的计时会重置，已触发的告警保留。阈值和回差详见[服务说明](../server/README.md)。

## 一条命令独立验收

```powershell
python tools/lab.py verify
```

这条命令可与主看板同时运行，无需预先初始化、设置端口或暂停主采集器。它创建随机名称的本地项目，检查匿名和错密连接、设备和看板权限、湿度边界、过期、消息服务停启及看板重启。临时采集器从 `iot` 网络发布并确认入库，再用看板容器的 IPv4 地址验证 TCP 8080 隔离策略。测试前后都会核对看板服务。

结果写入 `../tmp/warehouse-netops/evidence/local/` 下的新 JSON。退出码 0 表示本次软件检查通过。正常结束或测试失败后仅清理本次临时项目，若身份在运行中改变则停止清理并保留现场。底层 `tools/check_integration.py` 会重启目标服务，拒绝使用默认持续模拟项目。

旧版验收报告可用 `python virtualization/collect_status.py --history` 查阅。另见[虚拟现场](virtual-lab.md)与[交互拓扑](topology.html)。

## 常见问题

- **网页打不开**　看端口是否为 `18080`，用 `ps` 查容器。旧的 `127.0.0.1:8080` 属于另一套服务。
- **端口占用或身份不符**　不要删除卷或修改旧 `server/.env`。检查当前终端是否保留了测试项目和端口变量。默认项目为 `warehouse-netops-sim`，凭据和观测目录在 `server/runtime/warehouse-netops-sim/`，不要提交或分享。
- **提示发布冲突**　先等批量命令结束，停止 MQTTX 的定时发送。不要让多个客户端以同一个设备身份同时发布。批量发送期间仍可使用 `status` 和 `topology`。
- **版本不符或只有原来的单网接线**　从项目根目录重新运行 `simulate`。网络身份、端点或端口异常时先核对 Docker 项目来源，启动器不会自行断开不明容器。

## 可选联调

<details>
<summary>用 MQTTX Desktop 替换持续采集器</summary>

MQTTX 支持定时发送和自定义 Payload 脚本，可作为可视化的虚拟传感器。下载入口和脚本行为见官方文档。

- [MQTTX](https://mqttx.app/)
- [定时消息与脚本](https://mqttx.app/docs/advanced)

这一步可选。先启动本机模拟，再用 `python tools/lab.py pause` 暂停持续发送，在 MQTTX Desktop 中创建设备连接。退出定时发送后再运行 `resume`。

| 字段 | 内容 |
| --- | --- |
| Host | `mqtt://127.0.0.1` |
| Port | `11883` |
| Client ID | `cabinet-01-simulator`，与固件/看板 ID 分开 |
| Username | `cabinet-01` |
| Password | 仅在本机从 `server/runtime/warehouse-netops-sim/device.env` 复制 `MQTT_DEVICE_PASSWORD` |
| MQTT Version | `5.0` |
| Topic | `warehouse/cabinet-01/telemetry` |
| QoS | `1` |
| Retain | 关闭 |
| Payload | JSON，初始 `{}` |

将 `examples/mqttx-temperature.js` 复制到 Script → Function，保存并选择用于 Publish。开启 Timed messages，每 5 秒发送一次。脚本用定时发送的 index 生成递增 seq。设备角色只允许发布，观察消息请用另一个只读账号 `warehouse-dashboard` 连接并订阅精确主题。该账号的 `MQTT_VIEWER_PASSWORD` 在同目录的 `.env` 中。VM 模拟发布器另需专属凭据和显式 `DEMO_MODE=true`，不得复用本机文件。

</details>

<details>
<summary>用 Wokwi 测试虚拟 ESP32 和 DHT22</summary>

Wokwi 支持 ESP32 Wi-Fi 和 DHT22。运行时可以拖动温度与湿度两个滑块，直接观察固件串口输出。`firmware/` 包含接线图与本地 Wokwi 配置。

- [DHT22 与温湿度滑块](https://docs.wokwi.com/parts/wokwi-dht22)
- [ESP32 Wi-Fi 与网关](https://docs.wokwi.com/guides/esp32-wifi)
- [VS Code 项目配置](https://docs.wokwi.com/vscode/project-config)

连接电脑上的 MQTT 时，启用 Wokwi 私有网关，将主机名填为 `host.wokwi.internal`。配置见 [Wokwi 联调](../firmware/WOKWI.md)。分享工程前移除本地凭据。

</details>

<details>
<summary>用 GNS3 另建分区实验</summary>

用 [GNS3 四网卡模板](https://github.com/GNS3/gns3-registry/blob/master/appliances/openwrt.gns3a)、[导入指南](https://docs.gns3.com/docs/using-gns3/beginners/import-gns3-appliance/)和 [Docker 测试终端](https://docs.gns3.com/docs/emulators/docker-support-in-gns3/)搭建独立环境。核对 WAN、办公、IoT 和服务区的网卡映射后，使用 `router/virtual-router.sh` 配置 x86 虚拟路由器。

</details>
