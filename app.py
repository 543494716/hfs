import os
import sys
import json
import hashlib
import shutil
import zipfile
import io
import time
import socket
import struct
import tempfile
import ctypes
import threading
import uuid
from ctypes import wintypes

def is_port_in_use(port):
    """检查端口是否被占用"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(('0.0.0.0', port))
            return False
        except OSError:
            return True
from datetime import datetime
from functools import wraps
from flask import Flask, request, Response, jsonify, send_file, send_from_directory, render_template_string
from werkzeug.utils import secure_filename

app = Flask(__name__)
# 让 jsonify 返回中文而不是 \uXXXX 转义，避免浏览器直接展示错误时乱码
app.config['JSON_AS_ASCII'] = False

# 应用版本号（唯一数据源）：Web 端 /api/version 与 exe GUI 均从这里读取
APP_VERSION = '1.1.5'

shared_dir = '.'
PASSWORD_FILE = 'hfs_password.hash'
ADMIN_PASSWORD_FILE = 'hfs_admin_password.hash'
CONFIG_FILE = 'hfs_config.json'
UPLOAD_TEMP_DIR = 'hfs_uploads'


def get_app_dir():
    """程序所在目录：exe 模式为 exe 所在目录，源码模式为 app.py 所在目录。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_bundle_dir():
    """PyInstaller onefile 解包目录（_MEIPASS）；源码模式退回程序目录。"""
    return getattr(sys, '_MEIPASS', None) or get_app_dir()


# 静态资源（前端页面 / 主题 / 背景图）落盘目录。
# onefile 打包时内嵌资源解压在 %TEMP%\_MEIxxxx，该目录会被磁盘清理/杀软删掉，
# 导致运行中页面变成 404；因此启动时把资源同步到程序目录下的 hfs_resources，
# 运行期只从磁盘稳定位置读取。
RESOURCE_DIR_NAME = 'hfs_resources'

# 需要同步到 RESOURCE_DIR_NAME 的资源（相对路径），目录会递归复制
RESOURCE_ITEMS = ('templates', 'hfs_icon.ico')

_resources_ready = False


def get_local_resource_dir():
    """兜底的资源目录：程序目录不可写（如装在 Program Files）时使用。"""
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'HFSManager', RESOURCE_DIR_NAME)


def _remove_path(path):
    """删除文件或目录（含只读文件）；不存在或删不掉时静默忽略。

    只用于清理自己生成的历史资源副本，失败也不影响后续复制。
    """
    if not os.path.exists(path):
        return

    def _on_error(func, target, _exc_info):
        # 只读属性会导致删除失败，去掉后重试一次
        try:
            os.chmod(target, 0o666)
            func(target)
        except OSError:
            pass

    try:
        if os.path.isdir(path):
            shutil.rmtree(path, onerror=_on_error)
        else:
            os.chmod(path, 0o666)
            os.remove(path)
    except OSError:
        pass


def _copy_items(src_dir, dst_root):
    """把 RESOURCE_ITEMS 从 src_dir 复制到 dst_root，先清空旧目录再复制。

    每次启动都重新解包一份，确保前端改动（index.html / 主题 CSS / 背景图）
    不会被上次残留的旧副本覆盖掉。
    """
    for item in RESOURCE_ITEMS:
        src = os.path.join(src_dir, item)
        dst = os.path.join(dst_root, item)
        if not os.path.exists(src):
            continue
        if os.path.isdir(src):
            # 先删掉旧目录，避免新版本里已删除的文件仍然残留
            _remove_path(dst)
            for root, _dirs, filenames in os.walk(src):
                rel = os.path.relpath(root, src)
                target_dir = os.path.join(dst, rel) if rel != '.' else dst
                os.makedirs(target_dir, exist_ok=True)
                for name in filenames:
                    shutil.copy2(os.path.join(root, name), os.path.join(target_dir, name))
        else:
            _remove_path(dst)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)


def _copy_missing_resources():
    """每次启动都把内嵌资源重新解包到稳定目录（先清空再复制）。

    优先 exe 旁（便携），不可写时退回 %LOCALAPPDATA%\\HFSManager。
    """
    if not getattr(sys, 'frozen', False):
        # 源码模式直接读 templates 目录，不落盘、不产生多余副本
        return
    src_dir = get_bundle_dir()
    for dst_root in (os.path.join(get_app_dir(), RESOURCE_DIR_NAME), get_local_resource_dir()):
        if os.path.abspath(src_dir) == os.path.abspath(dst_root):
            return
        try:
            _copy_items(src_dir, dst_root)
            return
        except (OSError, IOError):
            # 程序目录只读（Program Files / 只读介质）：换下一个位置
            continue


def prepare_resources():
    """启动时显式同步一次静态资源，避免首次请求时才做文件复制。"""
    global _resources_ready
    if not _resources_ready:
        _resources_ready = True
        _copy_missing_resources()


def get_resource_path(filename):
    """资源路径：优先稳定落盘目录，其次 exe 程序目录，最后 _MEIPASS。

    这样即使 %TEMP% 解包目录被清理，页面与主题资源仍然可用。
    """
    prepare_resources()

    candidates = [
        os.path.join(get_app_dir(), RESOURCE_DIR_NAME, filename),
        os.path.join(get_local_resource_dir(), filename),
        os.path.join(get_app_dir(), filename),
        os.path.join(get_bundle_dir(), filename),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[-1]


def get_data_path(filename):
    """可写数据（配置 / 密码哈希）：exe 模式放程序目录，源码模式放当前目录。

    绝不再写进 _MEIPASS 临时目录，避免配置改动随临时目录被清理而丢失。
    """
    if getattr(sys, 'frozen', False):
        return os.path.join(get_app_dir(), filename)
    return filename


def set_shared_dir(dir_path):
    global shared_dir
    shared_dir = dir_path


def load_config():
    config_path = get_data_path(CONFIG_FILE)
    if not os.path.exists(config_path):
        # 首次运行：若打包内带了默认配置，读它但不再写回临时目录
        bundled_path = get_resource_path(CONFIG_FILE)
        if os.path.exists(bundled_path):
            config_path = bundled_path
    if os.path.exists(config_path):
        with open(config_path, 'r') as f:
            config = json.load(f)
        if 'shared_dir' not in config or not config['shared_dir']:
            config['shared_dir'] = os.path.expanduser("~")
        if 'port' not in config:
            config['port'] = 8080
        return config
    return {'port': 8080, 'shared_dir': os.path.expanduser("~")}


def save_config(config):
    config_path = get_data_path(CONFIG_FILE)
    with open(config_path, 'w') as f:
        json.dump(config, f)


def verify_password(password):
    password_file = get_data_path(PASSWORD_FILE)
    if not os.path.exists(password_file):
        return True
    if not password:
        return False
    with open(password_file, 'r') as f:
        stored_hash = f.read().strip()
    return hashlib.sha256(password.encode()).hexdigest() == stored_hash


def verify_admin_password(password):
    admin_file = get_data_path(ADMIN_PASSWORD_FILE)
    if not os.path.exists(admin_file):
        return False
    if not password:
        return False
    with open(admin_file, 'r') as f:
        stored_hash = f.read().strip()
    return hashlib.sha256(password.encode()).hexdigest() == stored_hash


def check_password_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        data = request.get_json(force=True) if request.method == 'POST' else request.args
        password = data.get('password', '')
        if not verify_password(password):
            return jsonify({'success': False, 'error': '密码错误'}), 403
        return f(*args, **kwargs)
    return decorated


def get_file_info(path):
    try:
        stat = os.stat(path)
        is_dir = os.path.isdir(path)
        return {
            'name': os.path.basename(path),
            'path': path,
            'is_dir': is_dir,
            'size': stat.st_size if not is_dir else 0,
            'mtime': datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
        }
    except (OSError, IOError):
        return None


HIDDEN_FILES = {
    'hfs_password.hash', 'hfs_admin_password.hash', 'hfs_config.json',
    'hfs_config.json.bak', 'Thumbs.db', '.DS_Store', 'desktop.ini',
    'ehthumbs.db', 'ehthumbs_vista.db'
}

HIDDEN_PREFIXES = {'.', '~', '$', '@'}

HIDDEN_SUFFIXES = {'.tmp', '.temp', '.bak', '.swp', '.swo', '.old', '.orig', '.pyc'}

# 只过滤真正的缓存/临时目录，不过滤常见项目目录
CACHE_DIRS = {
    '__pycache__', '.cache', '.pytest_cache', '.mypy_cache', '.tox',
    '.next', '.nuxt', '.vuepress', '.docusaurus',
    '.gradle', '.idea', '.vscode', '.vs', '.svn', '.hg', '.git',
    '.eggs', 'hfs_uploads',
    # 程序自身的静态资源目录，不能出现在网页文件列表里
    RESOURCE_DIR_NAME.lower()
}


def resolve_admin_path(path):
    """管理员模式路径解析：绝对路径直接使用，相对路径拼接 shared_dir"""
    if os.path.isabs(path):
        return os.path.abspath(path)
    return os.path.abspath(os.path.join(shared_dir, path))


def is_hidden_entry(entry):
    if entry in HIDDEN_FILES:
        return True
    if any(entry.startswith(p) for p in HIDDEN_PREFIXES):
        return True
    if any(entry.endswith(s) for s in HIDDEN_SUFFIXES):
        return True
    name_lower = entry.lower()
    if name_lower in CACHE_DIRS:
        return True
    if 'temp_uploads' in name_lower or 'hfs_uploads' in name_lower:
        return True
    return False


def list_files(base_path, relative_path='.', sort_by='name', sort_order='asc', search=''):
    target_path = os.path.join(base_path, relative_path) if relative_path != '.' else base_path
    target_path = os.path.abspath(target_path)

    if not os.path.isdir(target_path):
        return []

    items = []
    try:
        for entry in os.listdir(target_path):
            if is_hidden_entry(entry):
                continue
            full_path = os.path.join(target_path, entry)
            rel_path = os.path.join(relative_path, entry) if relative_path != '.' else entry
            info = get_file_info(full_path)
            if info:
                info['path'] = rel_path
                if search and search.lower() not in entry.lower():
                    continue
                items.append(info)
    except (OSError, IOError):
        pass

    reverse = sort_order == 'desc'
    if sort_by == 'name':
        items.sort(key=lambda x: x['name'].lower(), reverse=reverse)
    elif sort_by == 'size':
        items.sort(key=lambda x: x['size'], reverse=reverse)
    elif sort_by == 'time':
        items.sort(key=lambda x: x['mtime'], reverse=reverse)

    return items


def get_drives():
    drives = []
    if sys.platform == 'win32':
        try:
            import string
            import ctypes
            kernel32 = ctypes.windll.kernel32
            bitmask = kernel32.GetLogicalDrives()
            for i in range(26):
                if bitmask & (1 << i):
                    drive = string.ascii_uppercase[i] + ':\\'
                    if os.path.exists(drive):
                        drives.append(drive)
        except:
            drives = ['C:\\']
    else:
        drives = ['/']
    return drives


# Windows Shell 回收站常量
_FO_DELETE = 3
_FOF_ALLOWUNDO = 0x40
_FOF_NOCONFIRMATION = 0x10
_FOF_NOERRORUI = 0x400
_FOF_SILENT = 0x4


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def delete_to_recycle(path):
    """把文件/文件夹移动到 Windows 回收站（支持多路径，双 \\0 结尾）。
    使用 Shell API SHFileOperationW，避免彻底删除。"""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return True  # 不存在视为成功
    # SHFileOperationW 要求路径用双 null 结尾，多路径用单个 \0 分隔
    pFrom = ctypes.create_unicode_buffer(path + '\0\0')
    op = _SHFILEOPSTRUCTW()
    op.hwnd = 0
    op.wFunc = _FO_DELETE
    op.pFrom = ctypes.cast(pFrom, wintypes.LPCWSTR)
    op.pTo = None
    op.fFlags = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_NOERRORUI | _FOF_SILENT
    op.fAnyOperationsAborted = False
    op.hNameMappings = None
    op.lpszProgressTitle = None
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0:
        raise OSError(f"移动到回收站失败，错误码: {result}")
    return True


def make_zip(files, base_path):
    """全量打包到内存 BytesIO（小文件用）"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        _walk_and_add(zf, files, base_path)
    buffer.seek(0)
    return buffer


def _walk_and_add(zf, files, base_path):
    """将 files 列表中的所有文件/目录写入 ZipFile 对象"""
    for file_path in files:
        if os.path.isabs(file_path):
            full_path = file_path
            arc_base = os.path.dirname(full_path)
        else:
            full_path = os.path.join(base_path, file_path)
            arc_base = base_path
        if os.path.isdir(full_path):
            for root, dirs, filenames in os.walk(full_path):
                for filename in filenames:
                    file_full = os.path.join(root, filename)
                    arcname = os.path.relpath(file_full, arc_base)
                    zf.write(file_full, arcname)
        elif os.path.isfile(full_path):
            arcname = os.path.relpath(full_path, arc_base)
            zf.write(full_path, arcname)


# 打包任务进度存储：task_id -> {'progress': 0-100, 'status': 'packing'|'done'|'error', 'phase': 'scanning'|'packing'|'done'|'error', 'error': str, 'zip_path': str}
_PACK_TASKS = {}
_PACK_TASK_LOCK = threading.Lock()


def _pack_progress_update(task_id, progress, status='packing', error=None, zip_path=None, phase='packing'):
    with _PACK_TASK_LOCK:
        task = _PACK_TASKS.get(task_id)
        if task is None:
            task = {'progress': 0, 'status': 'packing', 'phase': 'packing', 'error': None, 'zip_path': None, 'created': time.time()}
            _PACK_TASKS[task_id] = task
        task['progress'] = progress
        task['status'] = status
        task['phase'] = phase
        if error is not None:
            task['error'] = error
        if zip_path is not None:
            task['zip_path'] = zip_path


# 打包任务最大保留时长（秒）：超时未下载的任务连同临时 zip 一起清理，防止磁盘泄漏
_PACK_TASK_MAX_AGE = 30 * 60


def _cleanup_expired_pack_tasks():
    """清理过期打包任务及其临时 zip 文件；同时删除临时目录中无任务对应的孤儿 zip。
    在每次新建打包任务时调用，避免 prepare 后不下载导致临时文件永久残留。"""
    now = time.time()
    expired_paths = []
    with _PACK_TASK_LOCK:
        for tid in list(_PACK_TASKS.keys()):
            task = _PACK_TASKS[tid]
            # 终态任务（打包完成/已下载/已取消）超过保留时长、或任何任务超过 2 倍保留时长，都清理
            age = now - task.get('created', now)
            if (task['status'] in ('done', 'downloaded', 'aborted') and age > _PACK_TASK_MAX_AGE) or age > _PACK_TASK_MAX_AGE * 2:
                if task.get('zip_path'):
                    expired_paths.append(task['zip_path'])
                _PACK_TASKS.pop(tid, None)
    # 清理临时目录中的孤儿 zip（无任务对应的 hfs_stream_/hfs_zip_ 残留）
    try:
        import glob as _glob
        active = set()
        with _PACK_TASK_LOCK:
            for t in _PACK_TASKS.values():
                if t.get('zip_path'):
                    active.add(os.path.abspath(t['zip_path']))
        for pattern in ('hfs_stream_*.zip', 'hfs_zip_*.zip'):
            for p in _glob.glob(os.path.join(tempfile.gettempdir(), pattern)):
                ap = os.path.abspath(p)
                if ap not in active:
                    try:
                        # 只清理 10 分钟前的文件，避免误删正在写的 zip
                        if now - os.path.getmtime(p) > 600:
                            os.unlink(p)
                    except OSError:
                        pass
    except Exception:
        pass
    for p in expired_paths:
        try:
            os.unlink(p)
        except OSError:
            pass


def _iter_files(files, base_path):
    """迭代出所有待打包文件的 (完整路径, 归档名) 列表"""
    result = []
    for file_path in files:
        if os.path.isabs(file_path):
            full_path = file_path
            arc_base = os.path.dirname(full_path)
        else:
            full_path = os.path.join(base_path, file_path)
            arc_base = base_path
        if os.path.isdir(full_path):
            for root, _dirs, filenames in os.walk(full_path):
                for filename in filenames:
                    file_full = os.path.join(root, filename)
                    arcname = os.path.relpath(file_full, arc_base)
                    result.append((file_full, arcname))
        elif os.path.isfile(full_path):
            arcname = os.path.relpath(full_path, arc_base)
            result.append((full_path, arcname))
    return result


def prepare_zip_task(files, base_path, task_id):
    """后台线程执行：完整打包 zip 到临时文件，并实时更新进度到 _PACK_TASKS[task_id]。
    分两个阶段回报进度：
      - 扫描阶段：先遍历统计文件清单（大文件夹这一步也耗时，进度 1%~10%）
      - 压缩阶段：按已处理字节 / 总字节，进度 10%~100%"""
    def upd(pct, phase='packing', status='packing', error=None, zip_path=None):
        _pack_progress_update(task_id, pct, status=status, phase=phase, error=error, zip_path=zip_path)

    tmp_fd, tmp_path = tempfile.mkstemp(suffix='.zip', prefix='hfs_stream_')
    try:
        # 阶段1：扫描统计（对大文件夹可能耗时数秒）
        upd(1, phase='scanning')
        entries = _iter_files(files, base_path)
        total_bytes = 0
        for file_full, _arc in entries:
            try:
                total_bytes += os.path.getsize(file_full)
            except OSError:
                pass

        # 阶段2：压缩打包
        with os.fdopen(tmp_fd, 'wb') as tmpf:
            with zipfile.ZipFile(tmpf, 'w', zipfile.ZIP_DEFLATED) as zf:
                done = 0
                upd(10, phase='packing')
                for file_full, arcname in entries:
                    try:
                        zf.write(file_full, arcname)
                        done += os.path.getsize(file_full)
                    except OSError:
                        pass
                    if total_bytes and total_bytes > 0:
                        pct = 10 + int(min(90, done * 90 // total_bytes))
                    else:
                        pct = 50  # 无字节数时给个中间进度
                    upd(pct, phase='packing')
        upd(100, status='done', phase='done', zip_path=tmp_path)
    except BaseException as e:  # noqa
        upd(0, status='error', phase='error', error=str(e))
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def stream_zip(files, base_path):
    """流式打包：先把 zip 完整写入磁盘临时文件（zip 格式要求 header 完整），
    再按块流式读取发送。浏览器收到响应即弹出下载弹窗。"""
    tmp_fd, tmp_path = tempfile.mkstemp(suffix='.zip', prefix='hfs_stream_')
    try:
        # 1) 完整打包到临时文件
        with os.fdopen(tmp_fd, 'wb') as tmpf:
            with zipfile.ZipFile(tmpf, 'w', zipfile.ZIP_DEFLATED) as zf:
                _walk_and_add(zf, files, base_path)
        # 2) 流式读取发送（不占内存）
        with open(tmp_path, 'rb') as f:
            while True:
                chunk = f.read(1024 * 1024)  # 1MB chunks
                if not chunk:
                    break
                yield chunk
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


@app.route('/')
def index():
    # 资源已落盘到程序目录下的 hfs_resources，不再依赖 %TEMP% 解包目录
    template_dir = get_resource_path('templates')
    if not os.path.isdir(template_dir):
        return _resource_missing_page('templates 目录')
    return send_from_directory(template_dir, 'index.html', mimetype='text/html')


@app.route('/api/version')
def api_version():
    # 版本号对外接口，供 Web 端页头展示
    return jsonify({'version': APP_VERSION, 'name': 'HFS 文件管理器'})


@app.route('/templates/<path:filename>')
def templates_static(filename):
    # 主题静态资源（背景图 / 主题 CSS）：与 index() 使用同一套落盘资源目录
    template_dir = get_resource_path('templates')
    if not os.path.isdir(template_dir):
        return _resource_missing_page('templates 目录')
    return send_from_directory(template_dir, filename)


def _resource_missing_page(what):
    """资源缺失时的中文提示页，替代 Werkzeug 的英文 404 原文。"""
    html = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<title>页面资源缺失</title></head>'
        '<body style="font-family:Segoe UI,Microsoft YaHei,sans-serif;'
        'padding:40px;line-height:1.8;color:#333;">'
        '<h2 style="color:#dc3545;">页面资源缺失</h2>'
        f'<p>程序找不到前端资源（{what}）。</p>'
        '<p>可能是资源目录被清理或程序文件不完整。请关闭程序后重新启动；'
        '若仍无法访问，请重新下载或重新打包程序。</p>'
        '</body></html>'
    )
    return Response(html, status=500, mimetype='text/html')


@app.errorhandler(404)
def handle_404(_error):
    """把默认英文 404 换成中文提示，避免用户看到整页英文报错。"""
    if request.path.startswith('/api/'):
        return jsonify({'error': '接口不存在'}), 404
    html = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<title>页面不存在</title></head>'
        '<body style="font-family:Segoe UI,Microsoft YaHei,sans-serif;'
        'padding:40px;line-height:1.8;color:#333;">'
        '<h2 style="color:#dc3545;">页面不存在</h2>'
        '<p>请求的地址不存在。请返回到首页重新进入。</p>'
        '<p><a href="/" style="color:#0d6efd;">返回首页</a></p>'
        '</body></html>'
    )
    return Response(html, status=404, mimetype='text/html')


@app.route('/api/list', methods=['GET'])
def api_list():
    path = request.args.get('path', '.')
    sort_by = request.args.get('sort', 'name')
    sort_order = request.args.get('order', 'asc')
    search = request.args.get('search', '')

    items = list_files(shared_dir, path, sort_by, sort_order, search)

    has_password = os.path.exists(get_data_path(PASSWORD_FILE))

    return jsonify({
        'items': items,
        'current_path': path,
        'has_password': has_password,
    })


@app.route('/api/admin/has_password', methods=['GET'])
def api_admin_has_password():
    return jsonify({'has_password': os.path.exists(get_data_path(ADMIN_PASSWORD_FILE))})


@app.route('/api/admin/check_password', methods=['POST'])
def api_admin_check_password():
    data = request.get_json(force=True)
    password = data.get('password', '')
    valid = verify_admin_password(password)
    return jsonify({'valid': valid})


@app.route('/api/admin/set_password', methods=['POST'])
def api_admin_set_password():
    data = request.get_json(force=True)
    password = data.get('password', '')
    new_password = data.get('new_password', '')

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    if not new_password:
        return jsonify({'success': False, 'error': '新密码不能为空'})

    with open(get_data_path(ADMIN_PASSWORD_FILE), 'w') as f:
        f.write(hashlib.sha256(new_password.encode()).hexdigest())

    return jsonify({'success': True})


@app.route('/api/admin/list', methods=['GET'])
def api_admin_list():
    path = request.args.get('path', '.')
    password = request.args.get('password', '')
    sort_by = request.args.get('sort', 'name')
    sort_order = request.args.get('order', 'asc')
    search = request.args.get('search', '')

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    items = list_files(shared_dir, path, sort_by, sort_order, search)

    return jsonify({
        'items': items,
        'current_path': path,
    })


@app.route('/api/admin/list_drives', methods=['GET'])
def api_admin_list_drives():
    drives = get_drives()
    result = [{'path': d, 'name': d} for d in drives]
    return jsonify({'drives': result})


@app.route('/api/check_files_exist', methods=['POST'])
def api_check_files_exist():
    """检查文件是否已存在"""
    data = request.get_json(force=True)
    path = data.get('path', '.')
    files = data.get('files', [])  # 文件名列表

    target_dir = os.path.join(shared_dir, path)
    target_dir = os.path.abspath(target_dir)

    if not target_dir.startswith(os.path.abspath(shared_dir)):
        return jsonify({'error': '访问被拒绝'}), 403

    existing = []
    for f in files:
        full_path = os.path.join(target_dir, f)
        if os.path.exists(full_path):
            existing.append(f)

    return jsonify({'existing': existing})


@app.route('/api/admin/check_files_exist', methods=['POST'])
def api_admin_check_files_exist():
    """管理员模式检查文件是否已存在"""
    data = request.get_json(force=True)
    password = data.get('password', '')

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    path = data.get('path', '')
    files = data.get('files', [])

    target_dir = resolve_admin_path(path)

    existing = []
    for f in files:
        full_path = os.path.join(target_dir, f)
        if os.path.exists(full_path):
            existing.append(f)

    return jsonify({'existing': existing})


@app.route('/api/download/single', methods=['GET'])
@app.route('/api/download/single/<path:file_path>', methods=['GET'])
def api_download_single(file_path=None):
    # 优先使用 query 参数，避免路径中的 %2F（编码斜杠）被浏览器规范化导致路径不匹配
    if file_path is None:
        file_path = request.args.get('path', '')
    if not file_path:
        return jsonify({'error': '缺少路径参数'}), 400
    full_path = os.path.join(shared_dir, file_path)
    full_path = os.path.abspath(full_path)

    if not full_path.startswith(os.path.abspath(shared_dir)):
        return jsonify({'error': '访问被拒绝'}), 403

    if not os.path.exists(full_path):
        return jsonify({'error': '文件不存在'}), 404

    if os.path.isdir(full_path):
        return jsonify({'error': '不能直接下载目录'}), 400

    # 显式设置 mimetype，避免 Flask 对 .apk 猜测为浏览器可内联的类型而无法正常下载
    ext = os.path.splitext(full_path)[1].lower()
    mimetype = 'application/vnd.android.package-archive' if ext == '.apk' else None
    return _serve_file_with_range(full_path, os.path.basename(full_path), mimetype)


def _sum_files_size(files, base_path):
    """统计所有待打包文件的总大小（原始未压缩字节数），用于前端进度条估算"""
    total = 0
    for file_path in files:
        if os.path.isabs(file_path):
            full_path = file_path
        else:
            full_path = os.path.join(base_path, file_path)
        if os.path.isdir(full_path):
            for root, _dirs, filenames in os.walk(full_path):
                for filename in filenames:
                    try:
                        total += os.path.getsize(os.path.join(root, filename))
                    except OSError:
                        pass
        elif os.path.isfile(full_path):
            try:
                total += os.path.getsize(full_path)
            except OSError:
                pass
    return total


def _do_download_batch(files):
    """批量下载公共逻辑：校验路径并流式返回 zip 下载"""
    if not files:
        return jsonify({'error': '没有选择文件'}), 400

    for file_path in files:
        full_path = os.path.join(shared_dir, file_path)
        full_path = os.path.abspath(full_path)
        if not full_path.startswith(os.path.abspath(shared_dir)):
            return jsonify({'error': '访问被拒绝'}), 403
        if not os.path.exists(full_path):
            return jsonify({'error': '文件不存在: ' + file_path}), 404

    # 统计总大小，放在响应头里供前端进度条估算
    total_size = _sum_files_size(files, shared_dir)
    # 流式打包：边压缩边传输，浏览器一收到数据立刻弹出下载弹窗
    return Response(
        stream_zip(files, shared_dir),
        mimetype='application/zip',
        headers={
            'Content-Disposition': 'attachment; filename="download.zip"',
            'X-Total-Size': str(total_size),
        },
    )


def _validate_batch_files(files):
    """校验批量下载文件路径，返回 (files, error)"""
    if not files:
        return None, '没有选择文件'
    for file_path in files:
        full_path = os.path.join(shared_dir, file_path)
        full_path = os.path.abspath(full_path)
        if not full_path.startswith(os.path.abspath(shared_dir)):
            return None, '访问被拒绝'
        if not os.path.exists(full_path):
            return None, '文件不存在: ' + file_path
    return files, None


@app.route('/api/download/batch/prepare', methods=['POST'])
def api_download_batch_prepare():
    """开始后台打包，返回 task_id 供前端轮询进度"""
    data = request.get_json(force=True) if request.is_json else request.form
    files = data.get('files', [])
    files, err = _validate_batch_files(files)
    if err:
        return jsonify({'success': False, 'error': err}), 400

    # 先清理过期任务和孤儿临时 zip，防止磁盘泄漏累积
    _cleanup_expired_pack_tasks()

    task_id = uuid.uuid4().hex
    _pack_progress_update(task_id, 0)
    t = threading.Thread(target=prepare_zip_task, args=(files, shared_dir, task_id), daemon=True)
    t.start()
    return jsonify({'success': True, 'task_id': task_id})


@app.route('/api/download/batch/progress', methods=['GET'])
def api_download_batch_progress():
    task_id = request.args.get('task_id', '')
    with _PACK_TASK_LOCK:
        task = _PACK_TASKS.get(task_id)
    if task is None:
        return jsonify({'success': False, 'error': '任务不存在'}), 404
    return jsonify({
        'success': True,
        'progress': task['progress'],
        'status': task['status'],
        'phase': task.get('phase', 'packing'),
        'error': task.get('error'),
    })


def _parse_range_header(range_header, size):
    """解析客户端 Range 请求头（只支持单段）。

    返回值：
      False —— 不是 Range 请求，应返回完整文件
      None  —— Range 无法满足，应返回 416
      (start, end) —— 闭区间，应返回 206 分段内容
    """
    if not range_header:
        return False
    value = range_header.strip()
    if not value.lower().startswith('bytes='):
        return False
    spec = value[6:].split(',')[0].strip()
    if '-' not in spec:
        return None
    start_s, _, end_s = spec.partition('-')
    start_s, end_s = start_s.strip(), end_s.strip()
    try:
        if start_s == '':
            # 后缀范围：取最后 N 字节
            length = int(end_s)
            if length <= 0:
                return None
            start = max(0, size - length)
            end = size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else size - 1
    except ValueError:
        return None
    if size <= 0 or start < 0 or start >= size or start > end:
        return None
    return start, min(end, size - 1)


def _serve_file_with_range(full_path, download_name, mimetype):
    """流式发送单个文件，显式支持 Range 断点续传（206 / 416）。

    与"下载已打包 zip"的 api_download_batch_download 保持一致：文本类响应
    一律声明 Accept-Ranges: bytes，浏览器/下载器中断后才能从断点继续。
    """
    try:
        file_size = os.path.getsize(full_path)
    except OSError:
        return jsonify({'error': '文件已失效'}), 410

    rng = _parse_range_header(request.headers.get('Range'), file_size)
    if rng is None:
        resp = Response('', mimetype=mimetype or 'application/octet-stream', status=416)
        resp.headers['Content-Range'] = 'bytes */%d' % file_size
        return resp

    if rng is False:
        start, end = 0, file_size - 1
    else:
        start, end = rng

    # 用闭区间 -1 的 0 字节文件：没有内容可读，直接给空响应
    if file_size <= 0:
        resp = Response(b'', mimetype=mimetype or 'application/octet-stream', status=200)
        resp.headers['Content-Disposition'] = 'attachment; filename="%s"' % download_name
        resp.headers['Accept-Ranges'] = 'bytes'
        resp.headers['Content-Length'] = '0'
        return resp

    def generate(offset, length):
        with open(full_path, 'rb') as f:
            if offset:
                f.seek(offset)
            remaining = length
            try:
                while remaining > 0:
                    chunk = f.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            except GeneratorExit:
                raise
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

    headers = {
        'Content-Disposition': 'attachment; filename="%s"' % download_name,
        'Accept-Ranges': 'bytes',
    }
    if rng is False:
        resp = Response(generate(0, file_size), mimetype=mimetype or 'application/octet-stream', headers=headers)
        resp.headers['Content-Length'] = str(file_size)
    else:
        resp = Response(
            generate(start, end - start + 1),
            mimetype=mimetype or 'application/octet-stream',
            status=206,
            headers=headers,
        )
        resp.headers['Content-Range'] = 'bytes %d-%d/%d' % (start, end, file_size)
        resp.headers['Content-Length'] = str(end - start + 1)
    return resp


def _mark_aborted_if_not_downloaded(task_id):
    """把任务标记为中断。

    手机下载管理器常并发发起多个请求（预取 + 实际下载）。若其中一个已经完整传完
    并标记 downloaded，另一个被取消的请求不能把状态回退成 aborted，否则前端会误报"下载已中断"。
    """
    with _PACK_TASK_LOCK:
        task = _PACK_TASKS.get(task_id)
        if task is not None and task.get('status') == 'downloaded':
            return
    _pack_progress_update(task_id, 100, status='aborted', phase='aborted')


@app.route('/api/download/batch/download', methods=['GET'])
def api_download_batch_download():
    """下载已打包好的 zip 文件（支持重复下载与断点续传）。

    状态流转：done -> downloading -> downloaded(传完) / aborted(客户端取消或断开)。

    关键点（移动端 0 字节卡住的根因）：
      1. 临时 zip 不在单次传输结束时删除。手机浏览器下载管理器常见的"先探测/先取消再重试"、
         并发发起两个请求、断点续传都会二次请求同一任务；之前第一次传完就删文件，
         第二次只能拿到 409，下载栏里就是一个 0 字节、永远不动的文件。
         zip 改为由 _cleanup_expired_pack_tasks 按过期时间统一回收。
      2. 已完成/传输中/中断过的任务都允许再次下载，不再只认 status == 'done'。
      3. 支持 Range 请求（206），手机下载管理器断点续传、分片请求需要它。
    """
    task_id = request.args.get('task_id', '')
    with _PACK_TASK_LOCK:
        task = _PACK_TASKS.get(task_id)
    if task is None:
        return jsonify({'error': '任务不存在'}), 404

    zip_path = task.get('zip_path')
    # 打包出错的任务没有 zip_path；done/downloading/downloaded/aborted 一律允许下载
    if not zip_path or not os.path.exists(zip_path):
        return jsonify({'error': '打包未完成'}), 409

    # 显式给出 Content-Length：浏览器据此显示下载进度条。
    # 不设置时 Werkzeug 会用 Transfer-Encoding: chunked 流式发送，浏览器拿不到总大小，
    # 下载进度条就一直是"未知大小"（用户反馈的"进度条不走"）。
    try:
        zip_size = os.path.getsize(zip_path)
    except OSError:
        return jsonify({'error': '打包文件已失效'}), 410

    rng = _parse_range_header(request.headers.get('Range'), zip_size)
    if rng is None:
        resp = Response('', mimetype='application/zip', status=416)
        resp.headers['Content-Range'] = 'bytes */%d' % zip_size
        return resp
    if rng is False:
        start, end = 0, zip_size - 1
    else:
        start, end = rng

    def generate(offset, length, whole):
        # 传输开始：标记 downloading（浏览器已开始接收数据）
        _pack_progress_update(task_id, 100, status='downloading', phase='downloading')
        try:
            with open(zip_path, 'rb') as f:
                if offset:
                    f.seek(offset)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            # 只有整份文件传完才算 downloaded；分段（Range/断点续传）只传了一部分，
            # 标成"已完成"会误导前端进度监控，这里保持 downloading 交给后续请求推进。
            if whole:
                _pack_progress_update(task_id, 100, status='downloaded', phase='downloaded')
        except GeneratorExit:
            # 客户端断开（浏览器下载框点了取消 / 连接中断）；zip 保留，允许用户重试
            _mark_aborted_if_not_downloaded(task_id)
            raise
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            _mark_aborted_if_not_downloaded(task_id)

    headers = {
        'Content-Disposition': 'attachment; filename="download.zip"',
        # 声明支持断点续传：手机下载器因此可以续传而不是留下 0 字节文件
        'Accept-Ranges': 'bytes',
    }
    if rng is False:
        resp = Response(generate(0, zip_size, True), mimetype='application/zip', headers=headers)
        resp.headers['Content-Length'] = str(zip_size)
    else:
        resp = Response(
            generate(start, end - start + 1, False),
            mimetype='application/zip',
            status=206,
            headers=headers,
        )
        resp.headers['Content-Range'] = 'bytes %d-%d/%d' % (start, end, zip_size)
        resp.headers['Content-Length'] = str(end - start + 1)
    return resp


@app.route('/api/admin/download/batch/prepare', methods=['POST'])
def api_admin_download_batch_prepare():
    """管理员模式批量打包准备：校验管理员密码与路径，启动后台打包并返回 task_id。
    progress / download 接口与普通模式共用（task_id 为随机 uuid，不可枚举）。"""
    data = request.get_json(force=True)
    password = data.get('password', '')
    files = data.get('files', [])

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403
    if not files:
        return jsonify({'success': False, 'error': '没有选择文件'}), 400
    for file_path in files:
        full_path = resolve_admin_path(file_path)
        if not os.path.exists(full_path):
            return jsonify({'success': False, 'error': '文件不存在: ' + file_path}), 404

    # 先清理过期任务和孤儿临时 zip，防止磁盘泄漏累积
    _cleanup_expired_pack_tasks()

    task_id = uuid.uuid4().hex
    _pack_progress_update(task_id, 0)
    # 管理员传的是绝对路径，_iter_files 对绝对路径自动以各自父目录为归档基准
    t = threading.Thread(target=prepare_zip_task, args=(files, shared_dir, task_id), daemon=True)
    t.start()
    return jsonify({'success': True, 'task_id': task_id})


@app.route('/api/download/batch', methods=['POST'])
def api_download_batch():
    data = request.get_json(force=True)
    files = data.get('files', [])
    return _do_download_batch(files)


@app.route('/api/download/batch', methods=['GET'])
def api_download_batch_get():
    # 支持 query 参数 files=a&files=b... 便于前端用原生 <a> 直链触发流式下载（手机端大文件友好）
    files = request.args.getlist('files')
    return _do_download_batch(files)


@app.route('/api/admin/download/single', methods=['GET'])
def api_admin_download_single():
    password = request.args.get('password', '')
    path = request.args.get('path', '')

    if not verify_admin_password(password):
        return jsonify({'error': '管理员密码错误'}), 403

    full_path = resolve_admin_path(path)

    if not os.path.exists(full_path):
        return jsonify({'error': '文件不存在'}), 404

    if os.path.isdir(full_path):
        return jsonify({'error': '不能直接下载目录'}), 400

    # 显式设置 mimetype，避免 Flask 对 .apk 猜测为浏览器可内联的类型而无法正常下载
    ext = os.path.splitext(full_path)[1].lower()
    mimetype = 'application/vnd.android.package-archive' if ext == '.apk' else None
    return _serve_file_with_range(full_path, os.path.basename(full_path), mimetype)


@app.route('/api/admin/download/batch', methods=['POST'])
def api_admin_download_batch():
    data = request.get_json(force=True)
    password = data.get('password', '')
    files = data.get('files', [])

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    if not files:
        return jsonify({'error': '没有选择文件'}), 400

    # 对于批量下载，每文件路径独立解析
    for file_path in files:
        full_path = resolve_admin_path(file_path)
        if not os.path.exists(full_path):
            return jsonify({'error': f'文件不存在: {file_path}'}), 404

    zip_buffer = make_zip(files, shared_dir)
    return send_file(
        zip_buffer,
        mimetype='application/zip',
        as_attachment=True,
        download_name='download.zip'
    )


@app.route('/api/upload', methods=['POST'])
def api_upload():
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': '没有文件'}), 400

    file = request.files['file']
    path = request.form.get('path', '.')
    relative_path = request.form.get('relative_path', '')

    target_dir = os.path.join(shared_dir, path)
    target_dir = os.path.abspath(target_dir)

    if not target_dir.startswith(os.path.abspath(shared_dir)):
        return jsonify({'success': False, 'error': '访问被拒绝'}), 403

    os.makedirs(target_dir, exist_ok=True)

    if relative_path:
        full_path = os.path.join(target_dir, relative_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        file.save(full_path)
    else:
        filename = secure_filename(file.filename) or file.filename
        file.save(os.path.join(target_dir, filename))

    return jsonify({'success': True})


def _collect_uploaded_chunks(upload_dir):
    """列出临时目录里已收到的分块下标（只认 chunk_<整数>）。"""
    uploaded = []
    if not os.path.exists(upload_dir):
        return uploaded
    for name in os.listdir(upload_dir):
        if not name.startswith('chunk_'):
            continue
        try:
            uploaded.append(int(name[len('chunk_'):]))
        except ValueError:
            continue
    uploaded.sort()
    return uploaded


# 上传临时分块的保留时长（秒）。用户暂停上传时故意保留分块以便续传，
# 但关掉页面就再没人来续传了，必须靠过期清理回收，否则磁盘会被慢慢吃满。
_UPLOAD_TEMP_MAX_AGE = 24 * 60 * 60

# 上传临时目录的数量上限：只保留最新的若干个续传目录。
# 光靠过期时间不够——一天之内可以积累几十个中断的上传，每个都占着几百 MB。
_UPLOAD_TEMP_KEEP_COUNT = 3

# "可能仍在传输中"的保护窗口（秒）：这段时间内写过文件的目录不参与数量裁剪。
# 没有这道保护，多文件排队上传时，裁掉的可能正是另一个文件正在写的目录，
# 该文件会因缺块而重传。正常传输时每块间隔远小于这个窗口，所以不影响清理效果。
_UPLOAD_TEMP_ACTIVE_SECONDS = 5 * 60


def _upload_dir_last_active(entry):
    """目录的最后活动时间：目录内最新文件的 mtime。

    暂停上传期间不再写入，这个时间就停住了，正好用来判断"多久没动了"。
    """
    newest = entry.stat().st_mtime
    try:
        for sub in os.scandir(entry.path):
            try:
                newest = max(newest, sub.stat().st_mtime)
            except OSError:
                continue
    except OSError:
        pass
    return newest


def _cleanup_upload_dirs():
    """回收上传临时目录：先按过期时间删，再按数量只保留最新 N 个。

    两个调用点：每收到一个分块时、每次上传合并完成时。
    不额外开清理线程，避免和上传主流程抢锁。
    """
    if not os.path.isdir(UPLOAD_TEMP_DIR):
        return
    now = time.time()
    try:
        entries = [e for e in os.scandir(UPLOAD_TEMP_DIR) if e.is_dir()]
    except OSError:
        return

    # 1) 过期清理：很久没动过的直接删
    idle = []
    for entry in entries:
        try:
            last = _upload_dir_last_active(entry)
        except OSError:
            continue
        if now - last > _UPLOAD_TEMP_MAX_AGE:
            shutil.rmtree(entry.path, ignore_errors=True)
        elif now - last < _UPLOAD_TEMP_ACTIVE_SECONDS:
            # 正在传输：完全不参与数量裁剪，也不占配额。
            # 否则它会把某个可续传的进度挤掉，而它自己传完就删了，白丢一份进度。
            continue
        else:
            idle.append((last, entry))

    # 2) 数量清理：安静的目录按最后活动时间倒序，只留最新 N 个
    if len(idle) <= _UPLOAD_TEMP_KEEP_COUNT:
        return
    idle.sort(key=lambda x: x[0], reverse=True)
    for _last, entry in idle[_UPLOAD_TEMP_KEEP_COUNT:]:
        shutil.rmtree(entry.path, ignore_errors=True)


def _safe_upload_dir(upload_dir):
    """只允许操作 UPLOAD_TEMP_DIR 下的目录，防止 file_hash 被构造成 ../ 越界删除。"""
    root = os.path.abspath(UPLOAD_TEMP_DIR)
    target = os.path.abspath(upload_dir)
    if target != root and not target.startswith(root + os.sep):
        return None
    if target == root:
        return None
    return target


def _merge_upload_chunks(upload_dir, target_file, file_hash, chunk_count, file_size,
                         content_hash=None):
    """把临时分块按顺序合并成目标文件，并校验完整性。

    校验分三层：
      1. 分块连续性（0..N-1 不能有缺口）
      2. 文件总字节数是否与 file_size 一致
      3. 内容 MD5 —— 只有客户端显式传 content_hash 时才做（可选，要读全文件）

    file_hash 只是断点续传的标识（前端用文件名+大小+修改时间生成），
    不是内容哈希，绝不能拿它当内容校验基准。
    返回 (ok, error_message)。
    """
    if not os.path.isdir(upload_dir):
        return False, '上传目录不存在，请重新上传'

    uploaded = _collect_uploaded_chunks(upload_dir)
    if not uploaded:
        return False, '没有收到任何分块'

    # 先查连续性，能直接指出缺的是第几块
    for expect, actual in enumerate(uploaded):
        if actual != expect:
            return False, '分块不连续：缺少第 %d 块' % expect

    if chunk_count and len(uploaded) != chunk_count:
        return False, '分块不完整：应有 %d 块，实际 %d 块' % (chunk_count, len(uploaded))

    tmp_target = target_file + '.part'
    try:
        with open(tmp_target, 'wb') as outfile:
            for idx in uploaded:
                with open(os.path.join(upload_dir, 'chunk_%d' % idx), 'rb') as infile:
                    shutil.copyfileobj(infile, outfile, 1024 * 1024)
        actual_size = os.path.getsize(tmp_target)
        if file_size and actual_size != file_size:
            os.remove(tmp_target)
            return False, '文件大小校验失败：期望 %d 字节，实际 %d 字节' % (file_size, actual_size)
        if content_hash:
            digest = hashlib.md5()
            with open(tmp_target, 'rb') as f:
                for block in iter(lambda: f.read(1024 * 1024), b''):
                    digest.update(block)
            if digest.hexdigest() != content_hash.lower():
                os.remove(tmp_target)
                return False, '文件内容校验失败（哈希不一致），请重新上传'
        # 先落到 .part 再原子替换，避免中途失败留下半截文件
        os.replace(tmp_target, target_file)
    except OSError as e:
        try:
            if os.path.exists(tmp_target):
                os.remove(tmp_target)
        except OSError:
            pass
        return False, '合并分块失败: %s' % e
    return True, None


@app.route('/api/upload/chunk_info', methods=['POST'])
def api_upload_chunk_info():
    data = request.get_json(force=True)
    file_hash = data.get('file_hash', '')
    filename = data.get('filename', '')
    chunk_count = data.get('chunk_count', 0)
    path = data.get('path', '.')

    upload_dir = os.path.join(UPLOAD_TEMP_DIR, file_hash)

    return jsonify({
        'uploaded_chunks': _collect_uploaded_chunks(upload_dir),
        'chunk_count': chunk_count,
    })


@app.route('/api/admin/upload/chunk_info', methods=['POST'])
def api_admin_upload_chunk_info():
    """管理员模式的分块探测：与普通模式同结构，额外校验管理员密码。"""
    data = request.get_json(force=True)
    password = data.get('password', '')
    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    file_hash = data.get('file_hash', '')
    chunk_count = data.get('chunk_count', 0)
    upload_dir = os.path.join(UPLOAD_TEMP_DIR, file_hash)

    return jsonify({
        'uploaded_chunks': _collect_uploaded_chunks(upload_dir),
        'chunk_count': chunk_count,
    })


@app.route('/api/upload/chunk', methods=['POST'])
def api_upload_chunk():
    path = request.form.get('path', '.')
    file_hash = request.form.get('file_hash', '')
    chunk_index = int(request.form.get('chunk_index', 0))

    if 'chunk' not in request.files:
        return jsonify({'success': False, 'error': '没有分块数据'}), 400

    chunk = request.files['chunk']
    upload_dir = os.path.join(UPLOAD_TEMP_DIR, file_hash)
    os.makedirs(upload_dir, exist_ok=True)

    chunk.save(os.path.join(upload_dir, f'chunk_{chunk_index}'))

    # 顺手回收过期目录（暂停上传后不再有人续传的情况）
    _cleanup_upload_dirs()

    return jsonify({'success': True})


@app.route('/api/upload/abort', methods=['POST'])
def api_upload_abort():
    """用户点了"取消"：删除该续传键下的所有临时分块，下次必须从头传。

    与"暂停"区分：暂停只是前端停止发请求，分块留在服务端以便续传。
    """
    data = request.get_json(silent=True) or {}
    file_hash = data.get('file_hash', '')
    if not file_hash:
        return jsonify({'success': False, 'error': '缺少 file_hash'}), 400

    upload_dir = _safe_upload_dir(os.path.join(UPLOAD_TEMP_DIR, file_hash))
    if upload_dir is None:
        return jsonify({'success': False, 'error': '非法的上传标识'}), 400

    shutil.rmtree(upload_dir, ignore_errors=True)
    return jsonify({'success': True})


@app.route('/api/admin/upload/abort', methods=['POST'])
def api_admin_upload_abort():
    """管理员模式的取消上传：与普通模式一致，只是多一道密码校验。"""
    data = request.get_json(silent=True) or {}
    password = data.get('password', '')
    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    file_hash = data.get('file_hash', '')
    if not file_hash:
        return jsonify({'success': False, 'error': '缺少 file_hash'}), 400

    upload_dir = _safe_upload_dir(os.path.join(UPLOAD_TEMP_DIR, file_hash))
    if upload_dir is None:
        return jsonify({'success': False, 'error': '非法的上传标识'}), 400

    shutil.rmtree(upload_dir, ignore_errors=True)
    return jsonify({'success': True})


@app.route('/api/upload/complete', methods=['POST'])
def api_upload_complete():
    data = request.get_json(force=True)
    file_hash = data.get('file_hash', '')
    filename = data.get('filename', '')
    path = data.get('path', '.')
    chunk_count = data.get('chunk_count') or 0
    file_size = data.get('file_size') or 0
    # 内容 MD5 可选：前端上传走元数据续传键，默认不做全文件校验
    content_hash = data.get('content_hash') or (
        file_hash if data.get('verify_content') else None)

    if not filename:
        return jsonify({'success': False, 'error': '缺少文件名'}), 400

    upload_dir = os.path.join(UPLOAD_TEMP_DIR, file_hash)
    target_dir = os.path.join(shared_dir, path)
    target_dir = os.path.abspath(target_dir)

    if not target_dir.startswith(os.path.abspath(shared_dir)):
        return jsonify({'success': False, 'error': '访问被拒绝'}), 403

    os.makedirs(target_dir, exist_ok=True)

    # 文件夹上传用 relative_path 保留子目录结构（与 /api/upload 的单次接口一致）
    relative_path = data.get('relative_path') or ''
    if relative_path:
        target_file = os.path.abspath(os.path.join(target_dir, relative_path))
        if not target_file.startswith(os.path.abspath(shared_dir)):
            return jsonify({'success': False, 'error': '访问被拒绝'}), 403
        os.makedirs(os.path.dirname(target_file), exist_ok=True)
    else:
        target_file = os.path.join(target_dir, filename)

    ok, error = _merge_upload_chunks(upload_dir, target_file, file_hash, chunk_count,
                                     file_size, content_hash)
    if not ok:
        # 校验失败时保留临时分块，前端重试时能直接续传缺失的部分
        return jsonify({'success': False, 'error': error}), 400

    shutil.rmtree(upload_dir, ignore_errors=True)

    # 本次上传目录已清理；顺手裁剪其它残留目录，只保留最新的若干个续传进度
    _cleanup_upload_dirs()

    return jsonify({'success': True})


@app.route('/api/admin/upload', methods=['POST'])
def api_admin_upload():
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': '没有文件'}), 400

    password = request.form.get('password', '')
    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    file = request.files['file']
    path = request.form.get('path', '.')
    relative_path = request.form.get('relative_path', '')

    target_dir = resolve_admin_path(path)

    try:
        os.makedirs(target_dir, exist_ok=True)

        if relative_path:
            full_path = os.path.join(target_dir, relative_path)
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            file.save(full_path)
        else:
            filename = secure_filename(file.filename) or file.filename
            file.save(os.path.join(target_dir, filename))

        return jsonify({'success': True})
    except PermissionError:
        return jsonify({'success': False, 'error': '上传失败: 权限不足'}), 403
    except Exception as e:
        return jsonify({'success': False, 'error': f'上传失败: {str(e)}'}), 500


@app.route('/api/admin/upload/chunk', methods=['POST'])
def api_admin_upload_chunk():
    password = request.form.get('password', '')
    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    path = request.form.get('path', '.')
    file_hash = request.form.get('file_hash', '')
    chunk_index = int(request.form.get('chunk_index', 0))

    if 'chunk' not in request.files:
        return jsonify({'success': False, 'error': '没有分块数据'}), 400

    chunk = request.files['chunk']
    upload_dir = os.path.join(UPLOAD_TEMP_DIR, file_hash)
    os.makedirs(upload_dir, exist_ok=True)

    chunk.save(os.path.join(upload_dir, f'chunk_{chunk_index}'))

    # 顺手回收过期目录（暂停上传后不再有人续传的情况）
    _cleanup_upload_dirs()

    return jsonify({'success': True})


@app.route('/api/admin/upload/complete', methods=['POST'])
def api_admin_upload_complete():
    data = request.get_json(force=True)
    password = data.get('password', '')
    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    file_hash = data.get('file_hash', '')
    filename = data.get('filename', '')
    path = data.get('path', '.')
    chunk_count = data.get('chunk_count') or 0
    file_size = data.get('file_size') or 0
    # 内容 MD5 可选：前端上传走元数据续传键，默认不做全文件校验
    content_hash = data.get('content_hash') or (
        file_hash if data.get('verify_content') else None)

    if not filename:
        return jsonify({'success': False, 'error': '缺少文件名'}), 400

    upload_dir = os.path.join(UPLOAD_TEMP_DIR, file_hash)
    target_dir = resolve_admin_path(path)

    try:
        os.makedirs(target_dir, exist_ok=True)

        # 文件夹上传用 relative_path 保留子目录结构（与 /api/upload 的单次接口一致）
        relative_path = data.get('relative_path') or ''
        if relative_path:
            target_file = os.path.abspath(os.path.join(target_dir, relative_path))
            if not target_file.startswith(os.path.abspath(target_dir)):
                return jsonify({'success': False, 'error': '访问被拒绝'}), 403
            os.makedirs(os.path.dirname(target_file), exist_ok=True)
        else:
            target_file = os.path.join(target_dir, filename)

        ok, error = _merge_upload_chunks(upload_dir, target_file, file_hash, chunk_count,
                                         file_size, content_hash)
        if not ok:
            # 校验失败时保留临时分块，前端重试时能直接续传缺失的部分
            return jsonify({'success': False, 'error': error}), 400

        shutil.rmtree(upload_dir, ignore_errors=True)

        # 本次上传目录已清理；顺手裁剪其它残留目录，只保留最新的若干个续传进度
        _cleanup_upload_dirs()

        return jsonify({'success': True})
    except PermissionError:
        return jsonify({'success': False, 'error': '上传失败: 权限不足'}), 403
    except Exception as e:
        return jsonify({'success': False, 'error': f'上传失败: {str(e)}'}), 500


@app.route('/api/delete', methods=['POST'])
def api_delete():
    data = request.get_json(force=True)
    password = data.get('password', '')
    files = data.get('files', [])

    if not verify_password(password):
        return jsonify({'success': False, 'error': '密码错误'}), 403

    for file_path in files:
        full_path = os.path.join(shared_dir, file_path)
        full_path = os.path.abspath(full_path)
        if not full_path.startswith(os.path.abspath(shared_dir)):
            return jsonify({'success': False, 'error': '访问被拒绝'}), 403
        try:
            delete_to_recycle(full_path)
        except PermissionError:
            return jsonify({'success': False, 'error': f'删除失败: 权限不足 ({file_path})'}), 403
        except Exception as e:
            return jsonify({'success': False, 'error': f'删除失败: {str(e)}'}), 500

    return jsonify({'success': True})


@app.route('/api/admin/delete', methods=['POST'])
def api_admin_delete():
    data = request.get_json(force=True)
    password = data.get('password', '')
    files = data.get('files', [])

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    for file_path in files:
        full_path = resolve_admin_path(file_path)
        try:
            delete_to_recycle(full_path)
        except PermissionError:
            return jsonify({'success': False, 'error': f'删除失败: 权限不足 ({file_path})'}), 403
        except Exception as e:
            return jsonify({'success': False, 'error': f'删除失败: {str(e)}'}), 500

    return jsonify({'success': True})


@app.route('/api/rename', methods=['POST'])
def api_rename():
    data = request.get_json(force=True)
    password = data.get('password', '')
    path = data.get('path', '')
    new_name = data.get('new_name', '')

    if not verify_password(password):
        return jsonify({'success': False, 'error': '密码错误'}), 403

    old_path = os.path.join(shared_dir, path)
    old_path = os.path.abspath(old_path)

    if not old_path.startswith(os.path.abspath(shared_dir)):
        return jsonify({'success': False, 'error': '访问被拒绝'}), 403

    new_path = os.path.join(os.path.dirname(old_path), new_name)

    if os.path.exists(new_path):
        return jsonify({'success': False, 'error': '目标已存在'})

    os.rename(old_path, new_path)
    return jsonify({'success': True})


@app.route('/api/admin/rename', methods=['POST'])
def api_admin_rename():
    data = request.get_json(force=True)
    password = data.get('password', '')
    path = data.get('path', '')
    new_name = data.get('new_name', '')

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    old_path = resolve_admin_path(path)

    new_path = os.path.join(os.path.dirname(old_path), new_name)

    if os.path.exists(new_path):
        return jsonify({'success': False, 'error': '目标已存在'})

    try:
        os.rename(old_path, new_path)
        return jsonify({'success': True})
    except PermissionError:
        return jsonify({'success': False, 'error': '重命名失败: 权限不足'}), 403
    except Exception as e:
        return jsonify({'success': False, 'error': f'重命名失败: {str(e)}'}), 500


@app.route('/api/mkdir', methods=['POST'])
def api_mkdir():
    data = request.get_json(force=True)
    path = data.get('path', '.')
    name = data.get('name', '')

    new_dir = os.path.join(shared_dir, path, name)
    new_dir = os.path.abspath(new_dir)

    if not new_dir.startswith(os.path.abspath(shared_dir)):
        return jsonify({'success': False, 'error': '访问被拒绝'}), 403

    if os.path.exists(new_dir):
        return jsonify({'success': False, 'error': '目录已存在'})

    os.makedirs(new_dir, exist_ok=True)
    return jsonify({'success': True})


@app.route('/api/admin/mkdir', methods=['POST'])
def api_admin_mkdir():
    data = request.get_json(force=True)
    password = data.get('password', '')
    path = data.get('path', '.')
    name = data.get('name', '')

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    parent_dir = resolve_admin_path(path)
    new_dir = os.path.abspath(os.path.join(parent_dir, name))

    if not new_dir.startswith(parent_dir):
        return jsonify({'success': False, 'error': '访问被拒绝'}), 403

    if os.path.exists(new_dir):
        return jsonify({'success': False, 'error': '目录已存在'})

    try:
        os.makedirs(new_dir, exist_ok=True)
        return jsonify({'success': True})
    except PermissionError:
        return jsonify({'success': False, 'error': '创建失败: 权限不足'}), 403
    except Exception as e:
        return jsonify({'success': False, 'error': f'创建失败: {str(e)}'}), 500


@app.route('/api/move', methods=['POST'])
def api_move():
    data = request.get_json(force=True)
    password = data.get('password', '')
    files = data.get('files', [])
    target_path = data.get('target_path', '')

    if not verify_password(password):
        return jsonify({'success': False, 'error': '密码错误'}), 403

    target_dir = os.path.join(shared_dir, target_path)
    target_dir = os.path.abspath(target_dir)

    if not target_dir.startswith(os.path.abspath(shared_dir)):
        return jsonify({'success': False, 'error': '访问被拒绝'}), 403

    os.makedirs(target_dir, exist_ok=True)

    for file_path in files:
        old_path = os.path.join(shared_dir, file_path)
        old_path = os.path.abspath(old_path)
        if not old_path.startswith(os.path.abspath(shared_dir)):
            continue
        basename = os.path.basename(old_path)
        new_path = os.path.join(target_dir, basename)
        if os.path.exists(new_path):
            new_path = os.path.join(target_dir, f'{os.path.splitext(basename)[0]}_{int(time.time())}{os.path.splitext(basename)[1]}')
        shutil.move(old_path, new_path)

    return jsonify({'success': True})


@app.route('/api/admin/move', methods=['POST'])
def api_admin_move():
    data = request.get_json(force=True)
    password = data.get('password', '')
    files = data.get('files', [])
    target_path = data.get('target_path', '')

    if not verify_admin_password(password):
        return jsonify({'success': False, 'error': '管理员密码错误'}), 403

    target_dir = resolve_admin_path(target_path)

    try:
        os.makedirs(target_dir, exist_ok=True)

        for file_path in files:
            old_path = resolve_admin_path(file_path)
            if not os.path.exists(old_path):
                continue
            basename = os.path.basename(old_path)
            new_path = os.path.join(target_dir, basename)
            if os.path.exists(new_path):
                new_path = os.path.join(target_dir, f'{os.path.splitext(basename)[0]}_{int(time.time())}{os.path.splitext(basename)[1]}')
            shutil.move(old_path, new_path)

        return jsonify({'success': True})
    except PermissionError:
        return jsonify({'success': False, 'error': '移动失败: 权限不足'}), 403
    except Exception as e:
        return jsonify({'success': False, 'error': f'移动失败: {str(e)}'}), 500


if __name__ == '__main__':
    prepare_resources()
    config = load_config()
    port = config.get('port', 8080)
    if is_port_in_use(port):
        print(f'错误: 端口 {port} 已被占用')
        new_port = port
        while is_port_in_use(new_port):
            new_port += 1
        print(f'建议使用端口: {new_port}')
        print(f'请修改 hfs_config.json 中的 "port" 字段为 {new_port}')
        input('按 Enter 键退出...')
        sys.exit(1)
    set_shared_dir(config.get('shared_dir', '.'))
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)
