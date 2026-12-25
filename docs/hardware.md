# 硬件采购清单

路由器负责分区和 WireGuard，服务电脑运行 Docker，采集端由 ESP32 和 DHT22 组成。接线与地址见[路由器配置](../router/README.md)，引脚见[固件说明](../firmware/README.md)。

## 必备物料

| 物品 | 最低数量 | 本项目要求与购买关键词 |
| --- | --- | --- |
| OpenWrt 无线路由器及匹配电源 | 1 套 | 至少 1 个独立 WAN、1 个 LAN；2.4 GHz 无线驱动支持至少两个 AP/SSID 并分别绑定网络；可运行受支持的 OpenWrt、firewall4、WireGuard、SSH/UCI。新购资源建议不低于 RAM 256 MB、Flash 128 MB，说明见下文。 |
| ESP32 开发板 | 1 块 | 搜索“ESP32 DevKit ESP32-WROOM-32E 4MB 已焊排针 USB转串口”。经典 ESP32-WROOM-32/32E、板载天线，能引出 GPIO4、3V3、GND。可买带 USB-C 的兼容开发板，按商品照片核对接口。 |
| DHT22 / AM2302 温湿度模块 | 1 个 | 优先三针、已焊排针、带数据脚上拉电阻的模块，支持 3.3 V 供电及逻辑。搜索“DHT22 AM2302 三针模块 3.3V”。 |
| 母对母杜邦线 | 1 排 | 2.54 mm、10–20 cm，至少 3 根；选已焊公排针的开发板和传感器可直接连接。 |
| USB 数据线 | 1 根 | 必须能传数据，接口匹配所买 ESP32；现有可用数据线可复用。用于烧录、串口和供电。 |
| RJ45 网线 | 2 根 | 成品 Cat5e 或 Cat6，1–2 m 即可；一根连接服务电脑到 LAN，一根连接模拟总部终端到 WAN。可多备 1 根。 |
| 服务电脑 | 复用 1 台 | 当前电脑已运行过项目 Docker 服务。采购规划可按 64 位系统、8 GB RAM、约 20 GB 可用磁盘起步；同时开虚拟机建议 16 GB RAM 和更多磁盘空间。 |
| 模拟总部终端 | 借用 1 台优先 | 一台能运行 WireGuard、浏览器和测试工具的旧笔记本/实验室电脑即可；需独立接入 WAN。办公 Wi-Fi 测试可用现有手机或笔记本轮流完成。 |

固件使用 `esp32dev` 板定义。参照 [ESP32-DevKitC V4](https://documentation.espressif.com/api/resource/path/docs/projects/esp-dev-kits/en/latest/esp32/esp32-devkitc/user_guide.html) 核对模组、USB 转串口和引脚。

## 路由器选型

建议 RAM ≥ 256 MB、Flash ≥ 128 MB，为安装、升级和排错预留空间。百兆有线与 2.4 GHz Wi-Fi 可满足实验需求。参见 [OpenWrt 支持设备与选购提示](https://openwrt.org/supported_devices)。

### 优先：GL.iNet GL-MT3000 / Beryl AX

官方规格为 512 MB RAM、256 MB NAND、一个 WAN 和一个 LAN，具备 2.4 GHz Wi-Fi；原配电源要求 5 V / 3 A。适合本项目的两条有线链路和无线分区，硬件余量充分。[官方规格](https://www.gl-inet.com/products/gl-mt3000/)

到货后按硬件版本选择[固件](https://dl.gl-inet.com/router/mt3000/openwrt24)，核对 `ubus`、`uci`、`fw4`、`wg`、无线多 AP 和实际端口，再适配脚本。

### 低预算备选：小米 AX3000T 的 RD03（MediaTek）版本

让卖家提供底部铭牌照片，确认型号为 MediaTek 平台的 RD03。对照 [OpenWrt 官方设备页](https://openwrt.org/toh/xiaomi/ax3000t) 区分 Qualcomm 平台的 RD03v2，核对原厂固件版本和安装方式。

给路由器卖家的询问文本：

> 请确认实际发货的完整型号与硬件版本，并提供底部标签照片。我要用于 OpenWrt 实验，需要 SSH/UCI、firewall4、WireGuard，以及 2.4GHz 同时运行两个独立 SSID。请说明原厂固件版本、匹配的固件来源和恢复方法；如果是 AX3000T，请确认发货版本为 MediaTek RD03。

## 按情况购买

| 物品 | 使用场景 | 要求 |
| --- | --- | --- |
| USB 有线网卡，0–2 个 | 服务电脑或借用的总部电脑没有 RJ45；或一台电脑承担两个隔离终端 | USB 3.x 转千兆 RJ45，明确支持所用 Windows / Linux。按两台终端缺少的网口数购买。 |
| 面包板，1 块 | 希望固定接线、使用裸传感器，或以后扩展电路 | 400 孔起步；若 ESP32 太宽遮住两侧孔位，可用两块小板。已焊针模块加杜邦线可先不用。 |
| 4.7 kΩ 电阻，若干 | 购买四脚裸 DHT22，或模块未带上拉 | DATA 上拉到 3.3 V；带上拉模块先核对电路，避免重复添加。 |
| ESP32 与 DHT22 各备 1 个 | 希望答辩时可快速替换损坏器件 | 选用相同型号，提前测试备件。 |
| 独立温湿度计，1 个 | 希望记录现场参考读数 | 与 DHT22 并排放置，记录同一时刻的读数。 |
| 传感器通风外壳、安装底板 | 接线验证后整理展示 | 保留传感器通风，避免与 ESP32 发热部件紧贴。 |

## 两种最低实验接法

服务电脑接路由器 LAN，总部电脑接 WAN。ESP32 接 IoT SSID，手机或笔记本接 Office SSID。

使用一台电脑时，给虚拟机分配独立网卡，让两块有线网卡分别连接 LAN 与 WAN。若电脑自带一个 RJ45，可再补一个 USB 网卡。

Docker、数据库和看板运行在服务电脑上。

## 可直接照着下单的最小组合

- 路由器一套：优先 GL-MT3000，带匹配电源；低预算按上述条件核验 RD03 备选。
- 经典 ESP32-WROOM-32/32E 开发板一块，4 MB Flash、板载 USB 转串口、排针已焊。
- DHT22 / AM2302 三针模块一个，已焊针、3.3 V 可用、带上拉。
- 母对母杜邦线一排；匹配 ESP32 的 USB 数据线一根；Cat5e/Cat6 网线两根。
- 缺少有线网口的电脑补 USB 网卡；总部终端先借用。

按购买平台报价核算预算，确认套装中的 ESP32 和传感器型号。

到货后先拍型号、版本和接口，再做上电、串口、传感器读数和路由器备份，随后完成分区及 VPN 联调。
