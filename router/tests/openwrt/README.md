# 离线 OpenWrt 规则回归

日常查看温湿度请用[本机模拟](../../../docs/simulation.md)。维护者可单独复核分区、隧道、WAN 中断或配置回退。来宾脚本会改写临时磁盘，始终通过一次性容器入口运行。

QEMU 在隔离的 amd64 Linux 容器中用临时副本启动 OpenWrt 25.12.6，运行 UCI、procd、fw4 和 nftables。网卡连接内部链路，测试监听器、工具和运行库随副本丢弃。

## 在项目根目录运行

需要 Python 3.11+ 和本机 Docker。以下命令首次运行时允许获取缺少的公开依赖并构建工具镜像。准备完成后，回归容器使用 `--network none`。日常复测省略 `--prepare`，缺少依赖会立即提示。

```sh
python tools/check_openwrt.py matrix --prepare
python tools/check_openwrt.py vpn --prepare
python tools/check_openwrt.py trial
python tools/check_openwrt.py bench
```

可单独运行任一模式。每次以退出码 0 为通过。工具只接受[锁定镜像](../../../images.lock.json)中的 x86-64 ext4 压缩文件，按顺序查找`../tmp/warehouse-netops/cache/openwrt/` 和已有虚拟实验镜像缓存。可加 `--base 文件路径` 指向本机已有的 `.img.gz`。原镜像只读，测试脚本和检查规则使用同一份临时副本。容器退出后销毁来宾磁盘。已缓存的镜像和安装包可供后续离线使用。

每次容器测试结束后，在 `../tmp/warehouse-netops/evidence/local/openwrt-模式-时间.json` 查看 `passed`、镜像与脚本摘要、阶段、逐项结果和计数。退出码为 0 且最后收到与本次模式对应的 `VERIFIED` 才记录通过。

## matrix · 五机分区与切换

四台终端各占一条链路。通过独立的路由表核对源地址、网关和回程。服务机 `192.168.30.10` 启动临时 HTTP 页面、MQTT 和系统自带的 SSH 监听器，反复新建 TCP 连接。

| 来源 | 8080 | 1883 | 22 | 访问另一个终端的 22 |
| --- | --- | --- | --- | --- |
| 办公区 192.168.10.100 | 通 | 超时 | 超时 | 到 IoT 超时 |
| IoT 192.168.20.100 | 超时 | 通 | 超时 | 到办公区超时 |
| WAN 192.168.200.254 | 超时 | 超时 | 超时 | — |
| 服务机本地对照 | 通 | 通 | 通 | — |

办公和 IoT 还要各自连通本机 22。稳定窗口去掉首尾各 5 秒，16 组 `CHECK` 每组至少两次符合预期且 `unexpected 0`。拒绝项按超时判定。按来源、目的地址和端口分别记录进入 fw4 前和经过过滤后的包数，见 `FORWARD`。禁止路径要有到达记录，通过数必须为零。各区 `DROP` 增量还要覆盖该区所有超时，重传可能贡献多个包。观测使用临时的 nftables 计数表。

应用前后 `fw4` 表编号必须保持一致。包括配置切换在内的整个测试期间，禁止路径只要连通一次，出现 `FORBIDDEN CONNECT` 就判失败。该版本的 [fw4 实现](https://github.com/openwrt/firewall4/blob/b6e5157527d361f99ad52eaa6da273cb0f2dfd59/root/sbin/fw4#L93-L106)在 restart 时先删除旧表，因此应用和恢复均使用 reload。

## vpn · 同一运维端的两条路径

使用与 `matrix` 相同的五台来宾。在路由器与 WAN 端加载 [OpenWrt 对应内核的组件](https://downloads.openwrt.org/releases/25.12.6/targets/x86/64/kmods/6.12.112-1-b4125196ecec75391093e1e2edeba490/)。先比对[依赖摘要](vpn-packages.sha256)，再由镜像自带的 apk 校验签名索引和依赖。若上游索引变更，先核查版本。临时密钥在容器内由 [WireGuard](https://www.wireguard.com/quickstart/) 生成。运维端监听 UDP 51830，OpenWrt 主动建立隧道，使用内核驱动和 netifd。

运维端前后交替使用 `192.168.200.254` 直连与 `10.89.0.1` 经隧道两种路径，每次切换都查出接口和源地址。在临时 OpenWrt 内对 WAN 执行 `ifdown` 和 `ifup`，核对接口状态及通往对端的路由。每段测 48 秒，判定区间同上。

| 阶段 | 明文直连 | 隧道连接服务机 | 办公与 IoT |
| --- | --- | --- | --- |
| BASE 已握手 | 三端口均超时 | 22、8080 通，1883 超时 | 沿用分区矩阵 |
| OUTAGE 停用 WAN | 超时或主机不可达 | 三端口均超时 | 沿用分区矩阵 |
| RESTORED 恢复 WAN | 三端口均超时 | 22、8080 通，1883 超时 | 沿用分区矩阵 |

每段 19 组 `CHECK`，包括 5 组本地对照。中断期间两条远程路径的转发计数应为零。此时明文直连的 `OFFLINE` 接受超时和 `No route to host`，分项数字见 `WAN-LOSS`。

## trial · 三机试用与回退

客户端在同一虚拟网卡上配置两个地址。每次使用新进程连接 `192.168.30.10:1883` 并发布 QoS 1 消息。`ACK` 表示收到了发布确认，`TIMEOUT` 仅统计 GNU timeout 返回 124。每段去掉前后 5 秒的切换区间，每个地址至少两次符合预期，意外结果必须为零。

| 日志阶段 | 登记端 192.168.20.100 | 对照端 192.168.20.101 |
| --- | --- | --- |
| BASE 初始允许 IoT | ACK | ACK |
| SENSOR 收窄至登记端 | ACK | TIMEOUT |
| BLOCK 临时关闭规则 | TIMEOUT | TIMEOUT |
| RESTORED 超时恢复 | ACK | TIMEOUT |

同时检查候选落盘、内核规则、确认、重复申请返回 `unchanged`，以及 180 秒确认窗口到期后的原规则。最后再启动一次未确认的临时规则，关机并用同一副本启动路由器，核对启动号变化、早启动恢复、原配置逐字节一致和运行策略。第二次启动的四个网卡都不连接外部网络。以退出码 0、八行 `CHECK` 全部 `unexpected 0` 和 `QCHECK BOOT recovered` 共同判定通过。

## bench · 单机四文件恢复

在隔离的 x86 副本上运行 [课堂模板](../../lab-router.sh)。用夹具提供无线电、WireGuard 工具、SSH 环境和缺少的辅助命令。切换 LAN 地址和防火墙规则。三次独立准备分别验证确认后主动回滚、等待 180 秒未确认自动回退、待确认期间正常关机后重新引导。每次都比对四份原始文件、LAN 地址、原转发链和旧目录复用拒绝。最后要求 `QCHECK BOOT recovered`。
