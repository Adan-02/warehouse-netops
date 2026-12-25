# ESP32 机柜温湿度采集端

目标板为普通 ESP32 DevKit / ESP32-WROOM-32，PlatformIO 的 `esp32dev` 板定义。ESP32-C3/S3 需要另选板定义和检查引脚。

## 接线

使用 DHT22（AM2302）温湿度采集器。VCC 接 ESP32 的 3V3，GND 接 GND，DATA 接 GPIO4，在 DATA 和 3V3 之间接 4.7 kΩ 上拉电阻。四脚裸器件的 NC 留空。带上拉电阻的模块按模块标注接线，确认 DATA 上拉到 3.3 V。购买后记录准确型号、引脚标识及模块是否已经带上拉。

## 配置与编译

1. 安装 PlatformIO Core 或 VS Code PlatformIO 扩展。
2. 将 `include/warehouse_config.example.h` 复制为 `include/warehouse_config.h`。
3. 填入 Warehouse-IoT 的 Wi-Fi 密码，以及服务端初始化后 `.env` 中的 `MQTT_DEVICE_PASSWORD`。用户名为 `cabinet-01`。配置文件只存本地。
4. 在本目录运行 `pio run -e esp32dev`。
5. 连接 USB 后用 `pio device list` 确认端口，再执行 `pio run -e esp32dev -t upload --upload-port COMx`。
6. 执行 `pio device monitor --port COMx --baud 115200`，观察 Captured 和 Published 记录。

Windows 下若 Xtensa 编译器报 `CreateProcess: No such file or directory`，先确认完整工具链已安装。过长的项目或工具缓存路径可能使编译命令超过 Windows 长度限制，可将项目和 `PLATFORMIO_CORE_DIR` 放到较短路径后重试。

编译产物和库依赖放在项目同级的 `tmp/warehouse-netops/firmware/`。在项目根目录使用本机 PlatformIO 环境构建三个目标。

```powershell
$env:PLATFORMIO_CORE_DIR = (Resolve-Path ../tmp/warehouse-netops/cache/platformio).Path
& '../tmp/warehouse-netops/cache/pio-venv/Scripts/python.exe' -B -m platformio run -d firmware -e esp32dev -e esp32dev-simulated -e esp32dev-wokwi
```

没有 `warehouse_config.h` 也可以编译，固件会使用示例配置并在串口提示补全凭据，然后暂停连接。构建和刷写都不会回显凭据。生成的固件包含本地凭据，应按本地敏感文件保管。

依赖固定为 Espressif32 6.10.0、PubSubClient 2.8、DHT sensor library for ESPx（DHTesp）1.19.0。ESP32 的 DHT22 仿真采用 Wokwi 推荐的 DHTesp 驱动。[Wokwi DHT22 文档](https://docs.wokwi.com/parts/wokwi-dht22)

## 数据接口

默认目标为 `192.168.30.10:1883`，从 IoT 分区通过路由访问。主题为 `warehouse/cabinet-01/telemetry`。

```json
{"device_id":"cabinet-01","seq":1,"temperature_c":24.75,"humidity_pct":45.5}
```

每 5 秒读取一次有效的温湿度对。温度范围为 −40 至 80°C，湿度为 0–100 %RH，两个读数都有效才生成一条消息。seq 对每个有效采样递增，重启后重新从 1 开始。每次启动生成 128 bit 随机 `boot_id`，编码为 32 位小写十六进制；网络重连继续使用同一标识。服务端用设备、启动标识和序号识别重复消息，重复投递不刷新新鲜度。

网络任务定时重连，传感器持续采集。队列保留最新样本，丢弃等待超过 10 秒的样本。消息使用 QoS 0、retain=false，兼容不含 boot_id 的旧版消息。

传感器未连接、读取失败、NaN 或任一读数越界时，只输出串口错误。看板将在无有效消息 20 秒后显示“采样过期”。重新接好传感器后，下一次成功采样会恢复发布。

## 明确的模拟模式

`pio run -e esp32dev-simulated` 构建台架测试版本，生成约 24°C、45 %RH 的测试值，串口标明 SIMULATED。按相同主题和协议验证 Wi-Fi → MQTT → 看板链路，服务端开启模拟模式。接入 DHT22 时使用 `esp32dev` 构建。

Wokwi 电路仿真入口为 `diagram.json` 和 `wokwi.toml`，构建环境为 `esp32dev-wokwi`，其中运行 DHT22 驱动并使用温度、湿度两个滑块。配置和网关条件见 [WOKWI.md](WOKWI.md)。

## 实物验收

- 室温下每 5 秒收到一条新消息，包含温度和湿度，seq 增长。
- 改变采集器附近环境，观察两个读数，并与参考温湿度计对照记录。
- 拔掉采集器，检查读数停止更新，20 秒后看板显示“采样过期”。
- 关闭并恢复 IoT Wi-Fi，串口采样继续，重连后恢复发送最新有效读数。
- 重启 ESP32，seq 归 1，服务端按接收时间接受新样本。
- 从 IoT 网络核对设备账号发布权限及其他主题的读写拒绝结果。
