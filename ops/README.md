# 观测与事件通知

两个独立的定时观测进程为看板提供网络状态，并将故障事件发送到可配置的 Webhook。

| 位置 | 观测内容 | 通信方式 |
| --- | --- | --- |
| 仓库服务机 | OpenWrt WAN、默认路由、指定 WireGuard peer、分区拒绝计数 | 专用 SSH 身份调用固定只读命令 |
| 广州运维端 | 服务机 HTTP、独立隧道路由与握手、远程不可达事件 | 从 `10.89.0.1` 主动访问现场，经过既有 SSH 22 回送结果 |

每 10 秒采集一次，单次探测超时 3 秒。每个快照带观测来源与时间，接收端设置自己的接收时间；35 秒没有新快照时，看板将该观测视为未知。WAN 接口、握手记录与实际 HTTP 可达性分别显示。

现场观测用 OpenWrt 返回的 `l3_device` 精确匹配 IPv4 默认路由，可区分 PPP、VLAN 与物理端口。接口已启用却缺少有效设备名时，WAN 显示未知。拒绝计数为 `null` 表示缺少对应链的有效计数器，读到零时显示 0。远端收到 HTTP 503 和没有响应会分开显示。

## 安装与检查

在项目根目录运行：

```sh
python virtualization/install_observers.py prepare
python virtualization/install_observers.py install
python virtualization/install_observers.py status
```

`prepare` 只生成本地私密代码包。`install` 使用已有的广州管理连接、服务机维护连接与本地路由器 COM1，安装独立账号、SSH 限制、脚本及定时器。它会核对广州受保护基线，并通过 COM1 固定路由器主机身份，不添加网络端口或修改防火墙规则。

`status` 只读取定时器和最近一轮诊断，分别输出 `timer` 与 `observation`。定时器 `active` 表示任务仍被调度；观测是否健康还要看周期时间和阶段结果。超过 35 秒没有新周期时显示 `unknown`，旧版本缺少阶段诊断时显示 `legacy_diagnostics_missing`。

现场快照位于 `/var/lib/warehouse-netops-observer/observations/local.json` 与 `remote.json`，看板只读挂载该目录。观测私钥留在相应观测主机，不进入容器。路由器 SSH 身份只能调用固定诊断命令；回送身份只能向固定接收器提交有界 JSON。

服务镜像的 SSH `AllowUsers` 保持原来的 `warehouse`。广州回送使用一把独立的 reporter key，限定来源为运维隧道地址、禁用转发和 PTY，并强制执行固定接收包装器。包装器核对协议与来源后立即降权到 `warehouse-observer`，由无 sudo／Docker 权限的进程写入快照。

| 通信 | 登录身份和密钥 | 固定命令与执行身份 |
| --- | --- | --- |
| 服务机 `192.168.30.10` → 路由器 `192.168.30.1` | `root`，`router_ed25519`，固定路由器主机身份 | `warehouse-observe-v1`，只读取指定网络状态 |
| 广州 `10.89.0.1` → 服务机 `192.168.30.10` | `warehouse`，`reporter_ed25519`，固定服务机主机身份 | `warehouse-report-v1`，包装器立即降权到 `warehouse-observer` 后接收 JSON |

源地址、目标、协议、密钥和主机身份在两个明确的 SSH 函数中固定，通知外发不复用维护身份。

项目定时器分别为 `warehouse-observer-site.timer`、`warehouse-observer-cloud.timer`。停止观测可以停用对应定时器，不影响应用服务或已有 WireGuard 接口。

## 目录与周期

代码中统一使用 `site` 和 `guangzhou` 表示位置。`cloud` 作为已有 CLI 角色、配置模板名及 systemd 文件名继续保留；快照中的身份一直是 `guangzhou`。

目录默认值集中在 `ops/paths.py`：

| 配置项 | 默认位置与内容 |
| --- | --- |
| `private_dir` | `/var/lib/warehouse-netops-observer/private`；密钥、主机身份、配置、通知数据库和备份 |
| `observations_dir` | `/var/lib/warehouse-netops-observer/observations`；看板只读快照 |

旧 `state_dir` 仍表示同一个私密目录，不会自动附加子目录或移动文件；同时提供新旧字段时必须指向同一位置。已安装环境的 outbox 和密钥路径保持原值。

广州一轮任务按探测、记录不可达事件、回送快照、同步事件变化、派发通知、维护备份依次执行。`NotificationState` 负责持久游标、队列与远程故障状态，旧 `DeliveryStore` 导入名保持兼容。

广州诊断写在私密目录的 `status.json`，现场诊断写在观测目录的 `site-status.json`。阶段名为 `probe`、`reachability`、`report`、`event_sync`、`dispatch`、`maintenance`，每项保留状态、固定原因码和最后成功时间。回送失败不阻止事件同步和已有通知重试，通知失败也不阻止备份；未启用 Webhook 明确显示 `disabled`。诊断不保存原始 SSH 错误、URL 或凭据。

## Webhook

广州端配置位于 `/var/lib/warehouse-netops-observer/private/config.json`，权限为 `0600`。未配置接收地址时，通知外发关闭。

```json
{
  "webhook": {
    "enabled": true,
    "url": "https://hooks.example.net/warehouse",
    "secret": "REPLACE_WITH_A_PRIVATE_SIGNING_SECRET",
    "allow_loopback_http_for_tests": false
  }
}
```

配置文件中的其它字段由安装器维护。接收地址和签名密钥留在私密配置中，命令行及日志不输出它们。发送端保持 HTTPS 证书验证，不跟随重定向。

通知正文包含 `delivery_id`、`source`、`event_id`、`transition`、`occurred_at` 和事件对象。`transition` 区分故障开始、恢复及观测中断。请求头 `Idempotency-Key` 等于稳定的 `delivery_id`；`X-Warehouse-Signature` 为 `sha256=` 加上原始请求体的 HMAC-SHA256 十六进制摘要。

接收端返回 2xx 后确认发送成功。超时、429、5xx 按退避重试，最多 8 次；其它 HTTP 错误进入失败记录。投递采用至少一次语义，接收端应按 `delivery_id` 去重。首次启用从当时的事件游标开始，历史事件仍可查询，不会作为新通知批量发送。

通知游标、发送队列与广州独立观测到的远程故障存放在私有 SQLite 中。事件入队与游标前进在同一事务完成，故障恢复也有独立的变化记录。断 WAN 时现场无法收到广州新快照，广州仍可记录自己的不可达事件；恢复后快照附带最近的远程故障时间。

每日生成一致性备份并保留最近 7 份，已关闭远程事件和已完成发送记录保留 180 天。正在发送、重试和活动故障不因清理而删除。私钥、主机身份记录和 Webhook 配置单独保管，不放入 Git。

### 事件同步中断后的处理

每个服务数据库在 `schema_meta` 中保存独立的 `event_stream_id`。恢复同库备份时此值不变。启用通知后，观测器核对事件流、持久游标、编号连续性，以及对应变化记录的摘要。

遇到 `event_cursor_mismatch`，新事件暂停入队，既有队列和游标保留。私有诊断的 `event_sync_block` 区分换库、游标回退、编号复用和记录缺口。先核对站点、版本、恢复记录和通知备份。误连其他站点应先纠正连接。清理过旧事件也可能造成缺口，需人工核对未发送记录。

在远端维护窗口内，用观测账号进入安装目录。第一条查看原游标、服务端事件流标识与最新编号。第二条会把已核对的缺口标为已处理，**跳过缺口内的历史通知**。需先备份队列、核清缺口并决定是否另行补报，再把 `REVIEW_ID` 替换为第一条返回的 `review_id`。两条命令均不派发通知。

```sh
python3 -m ops.observer guangzhou --config "$CONFIG" --inspect-event-baseline
python3 -m ops.observer guangzhou --config "$CONFIG" --accept-event-baseline REVIEW_ID
```

`CONFIG` 为上文的私有配置路径。第二条会重新读取服务端，仅当目标已启用、同步仍被阻止且来源、游标和变化记录均与复核结果一致时才更新。下一轮观测从新游标之后继续。

## 测试

```sh
python -m unittest discover -s ops/tests -v
```

测试使用临时 SQLite、假观测和本机 HTTP 接收端，覆盖来源限制、过期快照、重复与恢复事件、游标事务、签名、限流、超时和进程重启后的重试。测试用 HTTP 只允许显式开启的 loopback 地址。
