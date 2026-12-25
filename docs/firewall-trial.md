# 远程试用仓库防火墙规则

晚上值班时，总部想把温湿度上报权限收窄到登记的采集器。规则写错时，广州仍能打开看板。要判断采集器还能否工作，需要看它重新连接后有没有新的读数入库。

## 准备观察窗口

在办公 VM 的 Firefox 打开 `http://192.168.30.10:8080`，找到最后采样时间和数据状态。在 Windows 打开两个 PowerShell 窗口，都进入项目根目录。左窗口扮演广州网管，右窗口通过 VMware 串口操作 IoT 采集器。

先在左窗口执行只读预检。它从广州经过 WireGuard 读仓内服务。记录变更前的 HTTP 状态、采样时间和序号。

```powershell
python -m virtualization.firewall_trial preflight
```

首次准备此功能时，维护者从根目录运行 `python -m virtualization.install_firewall_trial install`；以后用 `python -m virtualization.install_firewall_trial check` 核对安装。Windows 需要能通过原有管理隧道访问广州管理地址 `10.77.0.1`。仓内采集器到 MQTT 的路径独立于这条管理通道。

## 第一轮：仅允许登记的采集器

左窗口执行下列命令。记下变更编号，等它提示可以重连。

```powershell
python -m virtualization.firewall_trial start sensor-only
```

收到提示后，在右窗口**执行一次**下面的命令。IoT VM 上的模拟采集器将重新启动，创建新的 MQTT 连接和启动标识。

```powershell
python virtualization/console_run.py iot 'sudo -n systemctl restart warehouse-sensor-sim'
```

看左窗口是否观察到新会话内的两条递增读数，以及路由器是否确认规则。分别记下证据。发布器重启后序号重新起算，比较序号时要看它们是否属于同一会话。确认成功后，收窄到 `192.168.20.100` 的规则成为新基线；第二轮将回到这份配置。

## 第二轮：误关 MQTT 放行规则

左窗口执行演练命令，收到重连提示后，在右窗口再执行一次同样的重启命令。

```powershell
python -m virtualization.firewall_trial start demo-block --exercise
```

保持办公看板打开，观察最后采样时间。约 20 秒没有新读数，数据状态会变为过期。180 秒确认窗口到期后，路由器自行恢复本次变更前的规则；模拟发布器由 systemd 自动重试。分别记录规则恢复和新读数到达的时间。右窗口只需重启一次。

## 结果核对

用 `python -m virtualization.firewall_trial status <变更编号>` 查询进度，意外断线后沿用原编号。`unchanged` 表示初始配置已符合目标，`verified_policy` 记录已核对的候选策略。每轮证据保存在 `evidence/`。

如果看到 `recovery_failed`，停止本轮演练，从路由器的 VMware 控制台核查当前防火墙及 `/etc/warehouse-firewall-trial/<变更编号>/original`。路由器会保留备份并阻止新的试用。若只有 Windows 到广州断连，先等本地回退窗口结束，连回管理通道后按原编号查询。

在路由器核对恢复的防火墙规则，在服务机核对最新采样序号和入库时间。
