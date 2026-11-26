# 树莓派部署与真实复测

> 当前交付状态：**文件就绪，待树莓派/Docker 目标环境实测**。本机没有 Docker/Mosquitto，不能把 A8/A10 写为 PASS。下文的命令、路径和验收项须在现场执行后留证。

## 0. 安全边界

- 当前 `edge/drivers` 只有 `sim_driver.py`。部署后首先验证的是“遥测、状态、告警、模拟控制”，**不能据此直接驱动真实水泵、滴灌阀或强电继电器**。
- 接入真实硬件前，必须完成驱动、电气隔离、看门狗、手动急停、失效安全（断网/掉电为 OFF）和现场联锁验证。真实设备执行 A6 的“强制 ON”演练时，必须使用隔离负载或维护模式，禁止对人、作物和管路造成风险。
- Mosquitto 不要裸露到公网。只允许服务器 IP 访问 1883，Web 只暴露反向代理端口。

## 1. 系统烧录与首次登录

1. 准备 Raspberry Pi 4/5（建议 4GB 以上）、质量合格的 5V/5A 电源、UPS、散热器和可靠 boot 介质。数据独立分区建议使用 SSD/USB 硬盘，不把 SQLite 长期放在 SD 卡。
2. 在电脑用 Raspberry Pi Imager 选择 **Raspberry Pi OS Lite 64-bit**。在高级设置中预先配置：
   - hostname，例如 `gh-pi`；
   - 管理用户 `gh` 和强密码；
   - SSH 公钥（优先禁用密码登录）；
   - 地区 `Asia/Shanghai`、键盘布局和 Wi-Fi/有线网络。
3. 启动后通过 SSH 登录，执行：

```bash
sudo apt update
sudo apt full-upgrade -y
sudo apt install -y python3 python3-venv python3-dev git curl ca-certificates \
  openssh-server avahi-daemon
sudo timedatectl set-timezone Asia/Shanghai
sudo hostnamectl set-hostname gh-pi
sudo reboot
```

4. 重启后确认时间、网络和磁盘：

```bash
ip -br address
timedatectl status
lsblk -o NAME,SIZE,FSTYPE,LABEL,PARTUUID,MOUNTPOINTS
df -h
```

## 2. 程序、虚拟环境与权限

示例部署到 `/opt/strawberry-greenhouse`，运行用户为系统用户 `gh`：

```bash
sudo useradd --system --home-dir /opt/strawberry-greenhouse \
  --shell /usr/sbin/nologin gh
sudo mkdir -p /opt/strawberry-greenhouse
# 将打包好的“智能系统-演示”目录复制为 /opt/strawberry-greenhouse。
# 不要复制 server/data、edge/*.db、node_modules、__pycache__ 等运行产物。
sudo chown -R root:gh /opt/strawberry-greenhouse
sudo chmod -R u=rwX,g=rX,o= /opt/strawberry-greenhouse
sudo python3 -m venv /opt/strawberry-greenhouse/venv
sudo /opt/strawberry-greenhouse/venv/bin/pip install --upgrade pip
sudo /opt/strawberry-greenhouse/venv/bin/pip install \
  -r /opt/strawberry-greenhouse/server/requirements.txt
sudo install -d -o gh -g gh -m 0750 /var/lib/strawberry-greenhouse
sudo install -o gh -g gh -m 0640 /opt/strawberry-greenhouse/server/config.yaml \
  /var/lib/strawberry-greenhouse/server.yaml
```

修改 `edge/config.yaml`（只读根文件系统部署时应在烧录/维护期完成）：

```yaml
site: gh01
broker:
  host: 192.168.1.10       # 实际 Mosquitto 主机
  port: 1883
  username: gh_app
  password: "<真实密码>"
agent:
  db_path: /var/lib/strawberry-greenhouse/edge_buffer.db
rules: /opt/strawberry-greenhouse/edge/rules/default_rules.json
```

- 保留 `devices.actuators` 的 `max_on_min`、互锁、手动接管窗口和安全态配置；生产参数必须现场复核。
- 含密码的配置设为 `root:gh`、`0640`，不要提交到 Git。
- `sim.speed` 是仿真倍率，真实传感器接入后应改为 1，并使用真实驱动。

## 3. Mosquitto 认证与 ACL

服务器和边缘在同一台 Pi 时：

```bash
sudo apt install -y mosquitto mosquitto-clients
sudo mosquitto_passwd -c /etc/mosquitto/passwd gh_app
sudo chown root:mosquitto /etc/mosquitto/passwd
sudo chmod 640 /etc/mosquitto/passwd
```

`/etc/mosquitto/conf.d/greenhouse.conf` 至少包含：

```conf
listener 1883 0.0.0.0
allow_anonymous false
password_file /etc/mosquitto/passwd
acl_file /etc/mosquitto/acl
persistence true
persistence_location /var/lib/mosquitto/
autosave_interval 60
```

将 `deploy/mosquitto/acl` 复制到 `/etc/mosquitto/acl`，把 `__MQTT_USERNAME__` 替换为 `gh_app`，权限设为 `root:mosquitto 0640`。当前 ACL 是 server/edge 共用应用账号；若要隔离两者，应拆成两个账号并分别收窄读写 topic。

```bash
sudo systemctl restart mosquitto
sudo systemctl enable mosquitto
# 有密码应成功；去掉 -u/-P 必须失败。
mosquitto_pub -h 127.0.0.1 -u gh_app -P '<真实密码>' \
  -t gh/gh01/healthcheck -m ok -q 1
mosquitto_pub -h 127.0.0.1 -t gh/gh01/healthcheck -m anonymous -q 1
```

启用 UFW 时只放行 SSH 和指定服务器来源的 MQTT，例如：

```bash
sudo ufw allow OpenSSH
sudo ufw allow from 192.168.1.20 to any port 1883 proto tcp
sudo ufw enable
```

## 4. edge systemd

创建 `/etc/strawberry-greenhouse/edge.env`（`root:gh 0640`）：

```ini
PYTHONUNBUFFERED=1
PYTHONUTF8=1
PYTHONDONTWRITEBYTECODE=1
```

安装随附单元：

```bash
sudo install -m 0644 deploy/gh-edge.service /etc/systemd/system/gh-edge.service
sudo systemctl daemon-reload
sudo systemctl enable --now gh-edge
systemctl status gh-edge --no-pager
journalctl -u gh-edge -f
```

`WorkingDirectory`、venv 中的 Python、配置路径和数据分区必须与现场一致。`Restart=always` 处理异常退出；`ProtectSystem=strict` 限制只写 `/var/lib/strawberry-greenhouse`。若使用远程 broker，可去掉单元中的 `mosquitto.service` 依赖。

可选服务器单元 `/etc/systemd/system/gh-server.service`：

```ini
[Unit]
Description=Strawberry Greenhouse API Server
Wants=network-online.target
After=network-online.target gh-edge.service

[Service]
User=gh
Group=gh
WorkingDirectory=/opt/strawberry-greenhouse
EnvironmentFile=/etc/strawberry-greenhouse/server.env
ExecStart=/opt/strawberry-greenhouse/venv/bin/python -m uvicorn server.app:app --host 0.0.0.0 --port 8080
Restart=always
RestartSec=3
TimeoutStopSec=30
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/strawberry-greenhouse

[Install]
WantedBy=multi-user.target
```

`server.env` 示例（权限 `root:gh 0640`）：

```ini
P2_CONFIG=/var/lib/strawberry-greenhouse/server.yaml
P2_DB_PATH=/var/lib/strawberry-greenhouse/p2.db
P2_RULES_PATH=/var/lib/strawberry-greenhouse/rules.json
ADMIN_TOKEN=<至少32字节随机值>
GUEST_TOKEN=<至少32字节随机值>
MQTT_HOST=127.0.0.1
MQTT_PORT=1883
MQTT_USERNAME=gh_app
MQTT_PASSWORD=<真实密码>
PYTHONUNBUFFERED=1
PYTHONUTF8=1
```

server 的 `MQTT_*`、`SITE`、`ADMIN_TOKEN`、`GUEST_TOKEN` 环境覆盖由 P3 主线提供；部署前用 `/api/health` 和权限回归确认已生效。正式机只由 nginx 暴露 8080，并配置 TLS。

### 4.1 视频服务（MediaMTX，P4）

视频只走局域网，不配置公网、STUN 或 TURN。树莓派使用 Linux arm64 二进制，Windows 使用 `tools/bin/mediamtx.exe`，两端配置文件结构一致。

```bash
cd /opt/strawberry-greenhouse
sudo install -d -o root -g gh -m 0750 tools/bin
sudo curl -fL -o tools/bin/mediamtx_v1.15.6_linux_arm64.tar.gz \
  https://ghfast.top/https://github.com/bluenviron/mediamtx/releases/download/v1.15.6/mediamtx_v1.15.6_linux_arm64.tar.gz
echo '09a51632e4457f830d69ecef4af6fb22596d26815468d0efd218dc4de571ad69  tools/bin/mediamtx_v1.15.6_linux_arm64.tar.gz' | sha256sum -c -
sudo tar -xzf tools/bin/mediamtx_v1.15.6_linux_arm64.tar.gz -C tools/bin mediamtx
sudo chown root:gh tools/bin/mediamtx
sudo chmod 0750 tools/bin/mediamtx
tools/bin/mediamtx --version
```

以 `deploy/mediamtx.yml` 为模板生成 `/etc/strawberry-greenhouse/mediamtx.yml`：

1. 注释整个测试 `paths:` 块，取消文件末尾“生产相机模板”的注释，填写四路相机 RTSP 地址。相机密码文件设 `root:gh 0640`。
2. 把 `webrtcAdditionalHosts` 改成树莓派当前 LAN IP；更换网络后必须重新核对。保持 `webrtcIPsFromInterfaces: no` 和 `webrtcICEServers: []`。
3. 把 `logFile` 的 `__ROOT__` 换成 `/var/lib/strawberry-greenhouse`。生产配置不再包含 `__FFMPEG__` 测试命令。
4. API 保持 `127.0.0.1:9997`，只供后端健康检查；浏览器使用 8889(WHEP/HTTP)、8189(WebRTC UDP) 和 8888(HLS)。

安装单元：

```bash
sudo install -m 0644 deploy/gh-mediamtx.service /etc/systemd/system/gh-mediamtx.service
sudo systemctl daemon-reload
sudo systemctl enable --now gh-mediamtx
systemctl status gh-mediamtx --no-pager
curl -fsS http://127.0.0.1:9997/v3/paths/list
```

后端 `server.yaml` 可覆盖视频地址（容器或反向代理场景必须显式设置对外主机）：

```yaml
video:
  api_url: http://127.0.0.1:9997
  public_host: 192.168.3.10
  scheme: http
  whep_port: 8889
  hls_port: 8888
```

UFW 示例仅放行局域网视频端口，不向公网映射：

```bash
sudo ufw allow from 192.168.3.0/24 to any port 8888 proto tcp
sudo ufw allow from 192.168.3.0/24 to any port 8889 proto tcp
sudo ufw allow from 192.168.3.0/24 to any port 8189 proto udp
```

验收打开 `http://<树莓派IP>:8080/?video=1`。A1–A5 的测试源验收在 Windows 已完成；真实相机只验配置模板（A6），现场补四路实机出画、夜视、断网恢复和延迟记录。不要在未确认相机编码时直接判定 WHEP 故障，先确认相机输出为 H.264。

## 5. NTP 与时间一致性

```bash
sudo apt install -y systemd-timesyncd
sudo timedatectl set-ntp true
timedatectl timesync-status
timedatectl status
```

要求 `NTP service: active`、`System clock synchronized: yes`，Pi 与服务器偏差小于 2 秒。时钟未同步时不要验收“2 分钟历史空洞”，因为告警、审计和曲线都依赖时间戳。

## 6. 只读根文件系统 + 独立数据分区

1. 用 `lsblk` 记录数据盘 `PARTUUID`。**格式化会销毁磁盘数据**，确认设备名后由现场人员执行，并把 `/var/lib/strawberry-greenhouse`、`/var/lib/mosquitto` 放到可写数据盘。
2. `/etc/fstab` 示例（占位符必须替换，根/boot 参数以实际文件系统为准）：

```fstab
PARTUUID=<根分区> / ext4 ro,noatime 0 1
PARTUUID=<boot分区> /boot vfat ro,noatime 0 2
PARTUUID=<数据分区> /var/lib/strawberry-greenhouse ext4 defaults,noatime,x-systemd.automount 0 2
tmpfs /tmp tmpfs nosuid,nodev,noexec,size=128m 0 0
tmpfs /var/tmp tmpfs nosuid,nodev,noexec,size=128m 0 0
```

Mosquitto 若也在 Pi 上，需为 `/var/lib/mosquitto` 增加独立可写挂载。SQLite WAL、edge outbox、规则和备份只写数据分区；系统日志使用 journald 的 `/run/log/journal`（易失）或集中日志，不写只读根盘。

3. 维护更新时临时挂为可写，完成后恢复：

```bash
sudo mount -o remount,rw /
sudo apt update && sudo apt full-upgrade -y
sudo sync
sudo mount -o remount,ro /
findmnt -no OPTIONS /
sudo -u gh test -w /var/lib/strawberry-greenhouse
```

4. 断电重启后复查 `findmnt /`、`systemctl status gh-edge mosquitto`、`/api/health`、最新遥测时间和数据目录属主。根盘为 `ro` 且数据盘可写才算通过。

## 7. UPS 与掉电测试

- Pi、交换机/路由器、Mosquitto 所在主机应接入 UPS；传感器和继电器控制电源还要有独立保险与失效安全设计。
- 以实际 UPS 型号安装 NUT（`nut-server`、对应驱动），在 `/etc/nut/ups.conf` 配置 `driver`/`port`，启动 `upsdrvctl`、`upsd`、`upsmon`。具体驱动名不能照抄其他型号。
- 在 `upsmon.conf` 配置低电池关机、市电中断延迟和关机前告警；MOS 的权限、密码和 TLS 按 NUT 现场文档设置。不要只用 Pi 软件掉电检测替代硬件看门狗。
- 验收：记录正常供电→拔市电→UPS 供电→低电告警→自动关机→恢复供电自动启动；确认数据库完整、pad/fert 未错误 ON、时间恢复同步。

## 8. 备份与恢复

备份必须离开 Pi 和根盘，建议加密后写到独立磁盘或异地对象存储。敏感项包括 SQLite、edge outbox、规则、server 配置、MQTT 密码、ACL 和 API token。

在线 SQLite 快照示例（避免直接 `cp` 正在写入的 WAL 数据库）：

```bash
sudo install -d -o gh -g gh -m 0700 /var/lib/strawberry-greenhouse/backups
sudo -u gh /opt/strawberry-greenhouse/venv/bin/python - <<'PY'
import sqlite3, time
from pathlib import Path
base = Path('/var/lib/strawberry-greenhouse')
stamp = time.strftime('%Y%m%d-%H%M%S')
for name in ('p2.db', 'edge_buffer.db'):
    src = base / name
    if src.exists():
        dst = base / 'backups' / (name + '.' + stamp)
        with sqlite3.connect(str(src)) as source, sqlite3.connect(str(dst)) as target:
            source.backup(target)
PY
```

同时备份配置和规则。T3 主线交付后，先运行 `python server/backup.py --help`，按实际参数使用 `export|import|restore`，保留数据库快照和导入校验结果。

恢复演练：

1. 停止 `gh-server`、`gh-edge`（以及同机 Mosquitto），记录停止前 `/api/overview`、历史曲线、日报和数据库行数。
2. 将快照恢复到数据分区，文件属主 `gh:gh`、权限 `0640`；恢复配置/规则/token 后检查哈希和 schema。
3. 用 `PRAGMA integrity_check` 检查 SQLite，再启动服务。
4. 对比恢复前后的环境值、设备状态、历史和日报；确认泵 `pad`、滴灌 `fert` 为 OFF。A3 要求总耗时不超过 10 分钟。
5. 在另一张盘或另一台 Pi 做一次真实恢复，不能只验证“备份文件存在”。

## 9. Docker 交付复测（有 Docker 的主机）

```bash
cd deploy
cp env.example .env
chmod 600 .env
# 修改所有 CHANGE_ME；密码/token 用 openssl rand -hex 32 生成。
docker compose config
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/api/health
```

检查项：

- `mqtt-init` 真正调用 `mosquitto_passwd` 生成密码文件；匿名连接失败，认证连接成功。
- mosquitto/server/web 均 healthy；`/api/overview` 和 `/ws` 经 nginx 可用。
- `server-data` 保存数据库/规则，`server-config` 保存运行配置，`mosquitto-data` 保存 broker 状态；容器重建后数据仍在。
- live 页面无 token 被拒，`ADMIN_TOKEN` 可控制，`GUEST_TOKEN` 调 `POST /api/cmd` 返回 403；无 `?source=live` 的演示页无需认证。
- 修改 MQTT 密码后必须强制重建一次性 init 服务，再重建 mosquitto/server；仅重启 server 不会更新密码文件。
- `docker compose down` 保留卷；`docker compose down -v` 会删除数据，属于破坏性操作。

## 10. 真实复测步骤与留证

```bash
cd /opt/strawberry-greenhouse
# A6 受管模式：临时 broker/server/agent，不影响现场服务。
venv/bin/python tools/p3_crash_recovery.py \
  --output /var/lib/strawberry-greenhouse/backups/crash-recovery.json

# A6 现场模式：先获取 systemd MainPID；脚本强杀后由 Restart=always 拉起。
SERVER_PID=$(systemctl show -p MainPID --value gh-server)
AGENT_PID=$(systemctl show -p MainPID --value gh-edge)
venv/bin/python tools/p3_crash_recovery.py \
  --base http://127.0.0.1:8080 --broker-port 1883 \
  --pid-server "$SERVER_PID" --pid-agent "$AGENT_PID" \
  --token "$ADMIN_TOKEN" \
  --output /var/lib/strawberry-greenhouse/backups/crash-recovery-onsite.json

# A7 长稳：必须真实等待 24 小时；Ctrl+C 会安全落盘但状态为 interrupted。
venv/bin/python tools/p3_soak.py \
  --base http://127.0.0.1:8080 --duration-hours 24 --sample-seconds 60 \
  --token "$ADMIN_TOKEN" --server-pid "$SERVER_PID" \
  --output /var/lib/strawberry-greenhouse/backups/soak-24h.json
```

A6 报告所有断言必须 PASS：历史最大空洞 ≤120 秒、崩溃前后 PID/服务确实恢复、`pad` 与 `fert` 均 OFF。A7 报告检查每分钟样本、WS 断连、未处理告警清单、server RSS 和整机内存曲线；RSS 为 `null` 时说明 psutil 不可用或 PID 无法识别，应安装 psutil 或用任务管理器补测，不能填 0。

## 11. 常见故障

- `gh-edge` 反复重启：查看 `journalctl -u gh-edge -n 100`；检查 broker 认证、ACL、配置文件属主、规则 JSON 和数据分区是否可写。
- server healthy 但 MQTT down：检查用户名/密码、ACL 和 broker 端口；不要把匿名开启当作修复。
- 根盘只读后启动失败：把数据库/outbox 路径改到数据分区，并确认 systemd `ReadWritePaths` 覆盖该路径。
- 历史空洞：先核对 NTP 和 agent 发布周期，再查 broker/agent 日志与 outbox 补发；不要修改时间戳掩盖故障。
