# version.py

VERSION_INFO = {
    "version": "2.3.0",          # Kanhai Quant（Yuri版）版本号
    "build_date": "2026-12-18",  # 构建日期
    "channel": "yuri",           # 更新通道（从本仓库 GitHub Releases 检查）
    "app_name": "Kanhai Quant（Yuri版）" # 应用名称
}


def get_version():
    """获取版本号"""
    return VERSION_INFO["version"]

def get_version_info():
    """获取完整版本信息"""
    return VERSION_INFO.copy()

def get_channel():
    """获取更新通道"""
    return VERSION_INFO["channel"]
