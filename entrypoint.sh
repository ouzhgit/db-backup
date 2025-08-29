#!/bin/bash
set -e

# 创建backup用户（如果不存在）
if ! id -u backup >/dev/null 2>&1; then
    echo "创建backup用户..."
    useradd -m backup
fi

# 确保备份目录存在且有正确权限（支持自定义 BACKUP_DIR，默认 /data/backup）
DEFAULT_BACKUP_DIR="/data/backup"
BACKUP_DIR_PATH="${BACKUP_DIR:-$DEFAULT_BACKUP_DIR}"

mkdir -p "$BACKUP_DIR_PATH"
chown -R backup:backup "$BACKUP_DIR_PATH"
mkdir -p /tmp/backups
chown -R backup:backup /tmp/backups
chown -R backup:backup /app
echo "备份目录: $BACKUP_DIR_PATH (已创建并授权给 backup)"

# 解析环境变量中的${VAR}格式
parse_env_vars() {
    # 直接设置重要变量的默认值
    : ${DB_TYPE:=mysql}
    : ${DB_HOST:=mysql-master}
    : ${DB_PORT:=3306}
    : ${DB_USER:=root}
    : ${DB_NAME:=nearoute-user-console}
    : ${OSS_ENDPOINT:=oss-cn-hongkong.aliyuncs.com}
    : ${OSS_BUCKET:=nearoute-backup}
    
    # 遍历所有环境变量
    for var in $(env | cut -d= -f1); do
        # 获取变量值
        val=$(eval echo \$$var)
        # 检查值是否包含${VAR}格式
        if [[ $val == *\$\{*\}* ]]; then
            # 提取变量名(支持多个变量替换)
            while [[ $val == *\$\{*\}* ]]; do
                pattern='\$\{([^}]+)\}'
                if [[ $val =~ $pattern ]]; then
                    inner_var="${BASH_REMATCH[1]}"
                    inner_val=$(eval echo \$$inner_var)
                    # 替换变量
                    val=${val//\$\{$inner_var\}/$inner_val}
                    # 设置环境变量
                    export $var="$val"
                    echo "已解析环境变量: $var = $val"
                else
                    break
                fi
            done
        fi
    done
    
    # 显式导出核心变量，确保它们被正确设置
    export DB_TYPE DB_HOST DB_PORT DB_USER DB_NAME OSS_ENDPOINT OSS_BUCKET
}

# 执行环境变量解析
parse_env_vars

# 显示数据库连接信息（不显示密码）
echo "数据库连接信息:"
echo "类型: ${DB_TYPE:-mysql}"
echo "主机: ${DB_HOST:-mysql-master}"
echo "端口: ${DB_PORT:-3306}"
echo "数据库: ${DB_NAME:-nearoute-user-console}"

# 切换到backup用户并运行主程序
if [ "$(id -u)" = "0" ]; then
    echo "以backup用户身份运行..."
    exec gosu backup /app/main.py "$@"
else
    echo "以当前用户身份运行..."
    exec /app/main.py "$@"
fi