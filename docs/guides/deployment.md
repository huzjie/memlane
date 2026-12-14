# 部署指南

memlane 是单机嵌入式组件，部署形态很轻。但有几个坑必须避开。

## 部署形态对照

| 形态 | 适用 | 需要什么 |
| --- | --- | --- |
| 进程内嵌 | 已有 Python 应用 | 无 |
| 独立 HTTP 服务 | 跨语言 | systemd / Docker |
| MCP 子进程 | AI 客户端集成 | 客户端配置 |
| 边侧容器 | 多租户 | Docker Compose / K8s |

## 必须避开的三个坑

### 坑 1：把数据目录放到 NFS / 网络盘

**SQLite 的 WAL 模式在网络文件系统上直接失效。**
表现是偶发的 `database is locked` 或数据丢失。

必须用本地磁盘。K8s 里要用 `hostPath` 或 `local` PV，
**不能**用 `ReadWriteMany` 的 NFS PV。

### 坑 2：多副本共享同一个数据库文件

SQLite 单写者，多进程写同一个文件会频繁抢锁。
而多副本（K8s replicas > 1）等于多进程。

**正确做法**：`replicas: 1` + 每个租户一个独立目录。
要横向扩展就按 tenant 分片（`multi_tenant` 预设），
而不是加副本。

### 坑 3：备份只备份 .db 文件

数据目录里有三个文件：

```
mydata/
  memlane.json          配置
  data/memlane.db       当前状态
  data/memlane.db-wal   WAL（可能正在写入）
  data/journal.jsonl    变更历史
```

**必须整个目录一起备份，且备份前先 checkpoint。**

```bash
# 正确做法：用 sqlite3 的在线备份
sqlite3 mydata/data/memlane.db ".backup '/backup/memlane-$(date +%F).db'"

# 或者停服务后 tar 整个目录
tar czf /backup/memlane-$(date +%F).tgz mydata/
```

直接 `cp memlane.db` 在 WAL 模式下会拿到不一致的快照。

## systemd

```ini
[Unit]
Description=memlane memory service
After=network.target

[Service]
Type=simple
User=memlane
Group=memlane
WorkingDirectory=/opt/memlane
ExecStart=/opt/memlane/venv/bin/python -m memlane serve \
    --config /var/lib/memlane/memlane.json \
    --host 127.0.0.1 --port 8765
Restart=on-failure
RestartSec=3

# 安全加固
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/memlane
CapabilityBoundingSet=
RestrictAddressFamilies=AF_UNIX AF_INET

# 资源限制
MemoryMax=512M
LimitNOFILE=8192

[Install]
WantedBy=multi-user.target
```

配套的定时任务：

```ini
# /etc/systemd/system/memlane-maintenance.service
[Unit]
Description=memlane maintenance

[Service]
Type=oneshot
User=memlane
ExecStart=/opt/memlane/venv/bin/python -m memlane ledger verify \
    --config /var/lib/memlane/memlane.json
ExecStartPost=/usr/bin/curl -fsS localhost:8765/health

# /etc/systemd/system/memlane-maintenance.timer
[Unit]
Description=Run memlane maintenance hourly

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
```

## Docker

```dockerfile
FROM python:3.11-slim

RUN useradd -r -u 10001 -m memlane
WORKDIR /app
COPY --chown=memlane:memlane memlane/ ./memlane/
COPY --chown=memlane:memlane configs/ ./configs/

USER memlane
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
    CMD python -c "import urllib.request; \
        urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=2)"

ENTRYPOINT ["python", "-m", "memlane"]
CMD ["serve", "--config", "/data/memlane.json", \
     "--host", "0.0.0.0", "--port", "8765"]
```

```yaml
# docker-compose.yml
services:
  memlane:
    build: .
    ports:
      - "127.0.0.1:8765:8765"
    volumes:
      - ./data:/data          # 必须是本地目录，不能是 NFS
    environment:
      - TZ=Asia/Shanghai
    deploy:
      resources:
        limits:
          memory: 512M
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "python", "-c",
             "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health')"]
      interval: 30s
```

**注意 `ports` 前的 `127.0.0.1:`** —— 不要写成 `"8765:8765"`，
那会监听所有网卡。

## Kubernetes

```yaml
apiVersion: apps/v1
kind: StatefulSet        # 必须 StatefulSet，不用 Deployment
metadata:
  name: memlane
spec:
  replicas: 1            # 必须 1，不要扩副本
  serviceName: memlane
  selector:
    matchLabels: {app: memlane}
  template:
    metadata:
      labels: {app: memlane}
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        fsGroup: 10001
      containers:
      - name: memlane
        image: registry.example.com/memlane:1.0.0
        args: ["serve", "--config", "/data/memlane.json",
               "--host", "0.0.0.0", "--port", "8765"]
        ports:
        - containerPort: 8765
          name: http
        volumeMounts:
        - name: data
          mountPath: /data
        resources:
          requests: {cpu: 100m, memory: 128Mi}
          limits:   {cpu: 1000m, memory: 512Mi}
        readinessProbe:
          httpGet: {path: /health, port: http}
          initialDelaySeconds: 3
          periodSeconds: 10
        livenessProbe:
          httpGet: {path: /health, port: http}
          initialDelaySeconds: 10
          periodSeconds: 30
  volumeClaimTemplates:
  - metadata:
      name: data
    spec:
      accessModes: ["ReadWriteOnce"]     # 必须 RWO，不能 RWX
      storageClassName: local-path       # 本地盘，不能是 NFS
      resources:
        requests:
          storage: 10Gi
```

三个 `必须` 都是硬约束，违反了会出问题：

- `replicas: 1` —— 多副本写同一个文件会锁死
- `ReadWriteOnce` —— `ReadWriteMany` 通常是 NFS
- `StatefulSet` —— 需要一个稳定身份绑定 PVC

### 多租户怎么扩

按 tenant 分片，每个分片一个 StatefulSet：

```
memlane-acme     → tenant=acme
memlane-globex   → tenant=globex
memlane-initech  → tenant=initech
```

路由层按 tenant 转发。这比"一个实例服务所有租户"简单得多，
而且故障隔离（一个租户的库坏了不影响其他）。

## nginx 前置

```nginx
upstream memlane {
    server 127.0.0.1:8765;
    keepalive 32;
}

server {
    listen 443 ssl http2;
    server_name memory.internal.example.com;

    ssl_certificate     /etc/ssl/memlane.crt;
    ssl_certificate_key /etc/ssl/memlane.key;

    # 只允许内网
    allow 10.0.0.0/8;
    deny all;

    location / {
        auth_basic "memlane";
        auth_basic_user_file /etc/nginx/memlane.htpasswd;

        proxy_pass http://memlane;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header X-Real-IP $remote_addr;

        # 记忆查询可能慢（大库），但 30s 足够
        proxy_read_timeout 30s;

        # 限制请求体
        client_max_body_size 1m;
    }

    location = /health {
        auth_basic off;         # 健康检查不要认证
        allow 127.0.0.1;
        deny all;
        proxy_pass http://memlane;
    }
}
```

## 备份策略

### 每日全量

```bash
#!/usr/bin/env bash
set -euo pipefail
DATA=/var/lib/memlane
BACKUP=/backup/memlane
STAMP=$(date +%F)

mkdir -p "$BACKUP"

# 在线备份数据库（WAL 安全）
sqlite3 "$DATA/data/memlane.db" ".backup '$BACKUP/memlane-$STAMP.db'"

# 账本是 append-only，直接拷就行
cp "$DATA/data/journal.jsonl" "$BACKUP/journal-$STAMP.jsonl"

# 记录 head_digest，用于日后验证备份完整性
python -m memlane ledger verify --config "$DATA/memlane.json" --json \
  | python -c "import json,sys; print(json.load(sys.stdin)['head_digest'])" \
  > "$BACKUP/head-$STAMP.txt"

# 保留 30 天
find "$BACKUP" -name 'memlane-*.db' -mtime +30 -delete
find "$BACKUP" -name 'journal-*.jsonl' -mtime +30 -delete
find "$BACKUP" -name 'head-*.txt' -mtime +30 -delete
```

### 恢复验证

备份不验证等于没备份。每月跑一次：

```bash
# 恢复到临时目录，跑 doctor
mkdir -p /tmp/restore-test
cp /backup/memlane/memlane-2026-12-01.db /tmp/restore-test/memlane.db
cp /backup/memlane/journal-2026-12-01.jsonl /tmp/restore-test/journal.jsonl
python -m memlane doctor --config /tmp/restore-test/memlane.json
```

## 监控指标

要盯的四个数：

| 指标 | 怎么取 | 告警阈值 |
| --- | --- | --- |
| 链校验 | `ledger verify --json` 的 `ok` | 任何一次 `false` |
| 库大小 | `ls -lh memlane.db` | > 5GB 或 7 天涨 50% |
| 账本大小 | `journal_bytes` | > 100MB 提示该压缩了 |
| 写入延迟 | 应用侧打点 | p99 > 100ms |

`/health` 返回的字段：

```json
{"ok": true, "version": "1.0.0", "atoms": 12483, "claims": 892,
 "scopes": 42, "journal_bytes": 8123441, "schema_version": 6}
```

## 上线检查清单

- [ ] 数据目录在本地盘（不是 NFS/CIFS）
- [ ] `replicas: 1`（不是多副本）
- [ ] PVC 是 `ReadWriteOnce`
- [ ] 目录权限对（容器内 uid 10001 可写）
- [ ] 备份脚本跑过至少一次，且验证过恢复
- [ ] `gc_dry_run` 保持 `true`
- [ ] 定时任务：每小时 `ledger verify`，每天备份
- [ ] HTTP 前面有认证（nginx basic auth 或应用层 JWT）
- [ ] `/health` 不需要认证但只允许内网
- [ ] 内存限制 512M 起（大库要调高）
- [ ] 时区设了（影响 `created_at` 的显示，不影响存储）
- [ ] 日志落盘且轮转（`serve` 默认打到 stdout）

## 容量估算

实测数据（2026-12，Python 3.11，普通 SSD）：

| 原子数 | 库大小 | 索引占比 | 账本大小 |
| --- | --- | --- | --- |
| 1,000 | 1.2 MB | 55% | 0.9 MB |
| 10,000 | 11 MB | 58% | 8.7 MB |
| 100,000 | 118 MB | 61% | 86 MB |

**索引占比随规模上升**，因为 bigram 数量线性增长而正文有重复。
100k 条时的 118MB 对单机来说不算大，但如果要更省，
可以把 `recall.budget_tokens` 调小配合更激进的 GC。

**账本约等于库的 0.7 倍**。100k 条时 86MB，
建议开启滚动（默认 8MB 切段，自动进 `archive/`）。
