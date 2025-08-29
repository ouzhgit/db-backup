## 项目说明

备份本地/集群数据库（MySQL、PostgreSQL），进行压缩与加密，上传至阿里云 OSS，并可按保留天数清理远端历史备份。另提供 `oss_fetch.py` 进行 OSS 文件的列出、下载与本地解密。

### 功能概览
- MySQL 单节点与集群（Group Replication 等）：`mysqldump` 导出
- PostgreSQL：`pg_dump` 导出
- 压缩加密：系统 `gzip` 压缩（.sql.gz）→ Fernet 加密（.sql.gz.enc）
- OSS 上传与过期清理（按 `RETENTION_DAYS`）
- 可选仅本地保存或上传后保留本地副本
- `oss_fetch.py` 列表、下载、解压/解密到本地

### 目录结构
```
backup_mysql/
  Dockerfile           # 构建备份服务镜像
  entrypoint.sh        # 入口脚本（创建用户与目录、解析环境后执行备份）
  main.py              # 备份主程序
  oss_fetch.py         # OSS 列出/下载/解密工具
  requirements.txt     # Python 依赖
```

## 构建与运行

### 构建镜像
```bash
docker build -t db-backup:latest .
```

### 运行（MySQL 单节点示例）
```powershell
docker run --rm ^
  -e DB_TYPE=mysql ^
  -e DB_HOST=mysql-host ^
  -e DB_PORT=3306 ^
  -e DB_USER=root ^
  -e DB_PASSWORD=your_pwd ^
  -e DB_NAME=your_db ^
  -e ENCRYPTION_KEY="your passphrase or Fernet key" ^
  -e ACCESS_KEY_ID=xxx ^
  -e ACCESS_KEY_SECRET=yyy ^
  -e OSS_BUCKET=your-bucket ^
  -e OSS_ENDPOINT=oss-cn-hongkong.aliyuncs.com ^
  -e BACKUP_DIR=/data/backup ^
  -e KEEP_LOCAL=true ^
  -v %cd%\backup:/data/backup ^
  db-backup:latest
```

### 运行（MySQL 集群示例）
```powershell
docker run --rm ^
  -e DB_TYPE=mysql ^
  -e MYSQL_CLUSTER=true ^
  -e DB_HOST=mysql-cluster-0 ^
  -e DB_PORT=3306 ^
  -e DB_USER=root ^
  -e DB_PASSWORD=your_pwd ^
  -e DB_NAME=your_db ^
  -e ENCRYPTION_KEY="your passphrase or Fernet key" ^
  -e MYSQL_SSL_MODE=REQUIRED ^                        # 或 VERIFY_CA/VERIFY_IDENTITY 配合 MYSQL_SSL_CA ^
  -e MYSQL_SSL_CA=/etc/ssl/certs/mysql-ca.pem ^
  -e BACKUP_DIR=/data/backup ^
  -e KEEP_LOCAL=true ^
  -v %cd%\backup:/data/backup ^
  db-backup:latest
```

### 运行（PostgreSQL 示例）
```powershell
docker run --rm ^
  -e DB_TYPE=postgresql ^
  -e DB_HOST=pg-host ^
  -e DB_PORT=5432 ^
  -e DB_USER=postgres ^
  -e DB_PASSWORD=your_pwd ^
  -e DB_NAME=your_db ^
  -e ENCRYPTION_KEY="your passphrase or Fernet key" ^
  -e ACCESS_KEY_ID=xxx ^
  -e ACCESS_KEY_SECRET=yyy ^
  -e OSS_BUCKET=your-bucket ^
  -e OSS_ENDPOINT=oss-cn-hongkong.aliyuncs.com ^
  -e BACKUP_DIR=/data/backup ^
  -e KEEP_LOCAL=true ^
  -v %cd%\backup:/data/backup ^
  db-backup:latest
```

## 关键环境变量/参数
- 数据库连接
  - `DB_TYPE`: `mysql` | `postgresql`
  - `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`
  - MySQL 集群：`MYSQL_CLUSTER=true`，额外加入 `--set-gtid-purged=OFF` 并文件名包含 `_cluster_`
  - MySQL TLS：`MYSQL_SSL_MODE`（`DISABLED|PREFERRED|REQUIRED|VERIFY_CA|VERIFY_IDENTITY`）、`MYSQL_SSL_CA`、`MYSQL_SSL_CERT`、`MYSQL_SSL_KEY`

- 本地与加密
  - `BACKUP_DIR`：本地备份目录（默认 `/data/backup`）
  - `ENCRYPTION_KEY`：可传入 Fernet 密钥（base64）或口令（程序会派生密钥）
  - `KEEP_LOCAL`：`true` 时上传后保留本地 `.sql.gz.enc` 与 `.sql`（中间文件仅在失败时保留）

- OSS 上传
  - `ACCESS_KEY_ID`, `ACCESS_KEY_SECRET`
  - `OSS_BUCKET`, `OSS_ENDPOINT`
  - `RETENTION_DAYS`：OSS 上保留天数（按路径中的日期 `database_backups/YYYYMMDD/` 进行清理）

## 产物命名规范
- 本地：`<DB_NAME>_YYYYMMDD_HHMMSS.sql.gz.enc`
- OSS 路径：`database_backups/YYYYMMDD/<文件名>`

## OSS 下载与解密（oss_fetch.py）
仅列出：
```bash
python oss_fetch.py --access-key-id XXX --access-key-secret YYY \
  --oss-bucket your-bucket --oss-endpoint oss-cn-hongkong.aliyuncs.com \
  --list --prefix database_backups/ --limit 50
```

下载并解密（最近 N 个或指定日期/Key）：
```bash
python oss_fetch.py --access-key-id XXX --access-key-secret YYY \
  --oss-bucket your-bucket --oss-endpoint oss-cn-hongkong.aliyuncs.com \
  --download --latest 2 --output-dir ./downloads \
  --encryption-key "your passphrase or Fernet key"
```

## 常见问题
- MySQL TLS/SSL 报错 2026（自签证书链）
  - 方案一（推荐）：提供受信 CA，并设置 `MYSQL_SSL_MODE=VERIFY_IDENTITY` 与 `MYSQL_SSL_CA=/path/to/ca.pem`
  - 方案二（过渡）：`MYSQL_SSL_MODE=REQUIRED`（仅加密不校验）

- 推送 Harbor 报 413/526
  - `413 Payload Too Large`：前置 Nginx/Ingress `client_max_body_size` 限制，放开或调大
  - `526 Invalid SSL Certificate`：代理/Cloudflare 到 Harbor 的证书链不完整或不匹配

- 密码出现在日志
  - 程序已改为通过 `MYSQL_PWD`/`PGPASSWORD` 传递，异常日志不再打印命令行明文密码

## 安全建议
- 机密用环境变量或 Secret 管理，避免写入镜像或代码
- `ENCRYPTION_KEY` 建议使用长随机口令（或直接传入已生成的 Fernet key）
- OSS AccessKey 建议使用 RAM 的最小权限策略

## 版本要求/依赖
- 基础镜像：`python:3.12-slim`
- 系统工具：`mariadb-client`（mysqldump）、`postgresql-client`（pg_dump）、`gzip`、`gosu`
- Python 依赖：见 `requirements.txt`（含 `oss2`, `cryptography` 等）

---
如需启用并行压缩（加速大文件），可改用 `pigz` 替代 `gzip`。需要的话告诉我，我会同时更新代码与 Dockerfile。


