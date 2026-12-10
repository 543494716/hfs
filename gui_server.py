import os
import sys
import json
import threading
import webbrowser
import datetime
import hashlib
import socket
from tkinter import Tk, Text, Scrollbar, END, messagebox, ttk
from tkinter import filedialog

CONFIG_FILE = 'hfs_config.json'
PASSWORD_FILE = 'hfs_password.hash'
ADMIN_PASSWORD_FILE = 'hfs_admin_password.hash'

# 版本号唯一数据源在 app.py 的 APP_VERSION，这里读取它；读不到时回退默认值
def get_app_version():
    try:
        import app as _app
        return getattr(_app, 'APP_VERSION', '1.1.0')
    except Exception:
        return '1.1.0'

APP_VERSION = get_app_version()

def get_app_dir():
    """程序所在目录：exe 模式为 exe 所在目录，源码模式为脚本所在目录。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))

RESOURCE_DIR_NAME = 'hfs_resources'

def get_local_resource_dir():
    """兜底资源目录：与 app.py 保持一致，程序目录不可写时使用。"""
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'HFSManager', RESOURCE_DIR_NAME)

def get_resource_path(filename):
    """资源路径：与 app.py 保持一致，优先落盘资源目录，最后退回 _MEIPASS。"""
    candidates = [
        os.path.join(get_app_dir(), RESOURCE_DIR_NAME, filename),
        os.path.join(get_local_resource_dir(), filename),
        os.path.join(get_app_dir(), filename),
        os.path.join(getattr(sys, '_MEIPASS', get_app_dir()), filename),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[-1]

def get_data_path(filename):
    """可写数据（配置 / 密码哈希）路径：exe 模式放程序目录，源码模式放当前目录。"""
    if getattr(sys, 'frozen', False):
        return os.path.join(get_app_dir(), filename)
    return filename

def get_all_local_ips():
    ips = []
    try:
        hostname = socket.gethostname()
        addrinfo = socket.getaddrinfo(hostname, None, socket.AF_INET)
        for info in addrinfo:
            ip = info[4][0]
            if ip and ip != '127.0.0.1' and ip not in ips:
                ips.append(ip)
    except:
        pass
    
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and ip != '127.0.0.1' and ip not in ips:
            ips.append(ip)
    except:
        pass
    
    if not ips:
        ips.append('127.0.0.1')
    
    return ips

def get_default_dir():
    """获取默认共享目录（exe所在目录）"""
    return os.path.dirname(os.path.abspath(sys.executable))

class HFSManager:
    def __init__(self, root):
        self.root = root
        self.root.title(f"HFS 文件管理器 v{APP_VERSION}")
        self.root.geometry("650x580")
        self.root.resizable(True, True)
        self.root.minsize(500, 450)

        # 程序一启动就把内嵌资源同步到稳定目录，首次同步较慢时不至于影响页面访问
        try:
            import app as _app
            _app.prepare_resources()
        except Exception:
            pass

        icon_path = get_resource_path('hfs_icon.ico')
        if os.path.exists(icon_path):
            self.root.iconbitmap(icon_path)
        
        self.server_thread = None
        self.server_running = False
        self.server = None
        
        self.load_config()
        self.create_widgets()
        
    def load_config(self):
        # 配置读写固定在可写位置（exe 旁），避免随 %TEMP% 解包目录被清理而丢失
        config_path = get_data_path(CONFIG_FILE)
        if not os.path.exists(config_path):
            bundled_path = get_resource_path(CONFIG_FILE)
            if os.path.exists(bundled_path):
                config_path = bundled_path
        if os.path.exists(config_path):
            with open(config_path, 'r') as f:
                self.config = json.load(f)
            if 'shared_dir' not in self.config or not self.config['shared_dir']:
                self.config['shared_dir'] = get_default_dir()
            elif not os.path.isabs(self.config['shared_dir']):
                self.config['shared_dir'] = os.path.abspath(self.config['shared_dir'])
            if 'port' not in self.config:
                self.config['port'] = 80
        else:
            self.config = {'port': 80, 'shared_dir': get_default_dir()}
    
    def save_config(self):
        config_path = get_data_path(CONFIG_FILE)
        with open(config_path, 'w') as f:
            json.dump(self.config, f)
    
    def create_widgets(self):
        style = ttk.Style()
        style.configure('TFrame', background='#f0f2f5')
        style.configure('TLabel', background='#f0f2f5', font=('Segoe UI', 10))
        style.configure('TButton', font=('Segoe UI', 10), padding=6)
        
        main_frame = ttk.Frame(self.root, padding="20")
        main_frame.pack(fill="both", expand=True)
        
        title_label = ttk.Label(main_frame, text="📁 HFS 文件管理器", font=('Segoe UI', 18, 'bold'))
        title_label.pack(pady=(0, 2))

        version_label = ttk.Label(main_frame, text=f"版本 v{APP_VERSION}",
                                  font=('Segoe UI', 9), foreground="#6c757d")
        version_label.pack(pady=(0, 18))
        
        port_frame = ttk.Frame(main_frame)
        port_frame.pack(fill="x", pady=5)
        ttk.Label(port_frame, text="端口号:").pack(side="left", padx=(0, 10))
        self.port_entry = ttk.Entry(port_frame, width=10)
        self.port_entry.insert(0, str(self.config['port']))
        self.port_entry.pack(side="left")
        
        dir_frame = ttk.Frame(main_frame)
        dir_frame.pack(fill="x", pady=5)
        ttk.Label(dir_frame, text="共享目录:").pack(side="left", padx=(0, 10))
        self.dir_entry = ttk.Entry(dir_frame, width=50)
        self.dir_entry.insert(0, self.config['shared_dir'])
        self.dir_entry.pack(side="left", fill="x", expand=True)
        browse_btn = ttk.Button(dir_frame, text="浏览", command=self.browse_dir)
        browse_btn.pack(side="right", padx=(10, 0))
        
        password_frame = ttk.Frame(main_frame)
        password_frame.pack(fill="x", pady=5)
        ttk.Label(password_frame, text="管理密码:").pack(side="left", padx=(0, 10))
        self.password_entry = ttk.Entry(password_frame, show="*", width=30)
        self.password_entry.pack(side="left", fill="x", expand=True)
        self.password_visible = False
        self.password_toggle_btn = ttk.Button(password_frame, text="👁️", command=self.toggle_password_visibility, width=3)
        self.password_toggle_btn.pack(side="left", padx=(5, 5))
        ttk.Label(password_frame, text="(留空不设置，用于普通模式操作验证)", font=('Segoe UI', 9)).pack(side="right")
        
        admin_password_frame = ttk.Frame(main_frame)
        admin_password_frame.pack(fill="x", pady=5)
        ttk.Label(admin_password_frame, text="管理员密码:").pack(side="left", padx=(0, 10))
        self.admin_password_entry = ttk.Entry(admin_password_frame, show="*", width=30)
        self.admin_password_entry.pack(side="left", fill="x", expand=True)
        self.admin_password_visible = False
        self.admin_password_toggle_btn = ttk.Button(admin_password_frame, text="👁️", command=self.toggle_admin_password_visibility, width=3)
        self.admin_password_toggle_btn.pack(side="left", padx=(5, 5))
        ttk.Label(admin_password_frame, text="(留空不设置，用于进入管理员模式)", font=('Segoe UI', 9)).pack(side="right")
        
        ip_frame = ttk.Frame(main_frame)
        ip_frame.pack(fill="x", pady=10)
        ttk.Label(ip_frame, text="本机IP地址:").pack(anchor="w")
        self.ip_text = Text(ip_frame, height=3, wrap="word", state="disabled", font=('Segoe UI', 9))
        self.ip_text.pack(fill="x")
        self.update_ip_list()
        
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(fill="x", pady=10)
        
        self.start_btn = ttk.Button(button_frame, text="启动服务器", command=self.start_server)
        self.start_btn.pack(side="left", padx=(0, 10))
        
        self.stop_btn = ttk.Button(button_frame, text="停止服务器", command=self.stop_server, state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 10))
        
        self.open_btn = ttk.Button(button_frame, text="打开浏览器", command=self.open_browser, state="disabled")
        self.open_btn.pack(side="left")
        
        status_frame = ttk.Frame(main_frame)
        status_frame.pack(fill="x")
        ttk.Label(status_frame, text="状态:").pack(side="left")
        self.status_label = ttk.Label(status_frame, text="已停止", foreground="#dc3545")
        self.status_label.pack(side="left", padx=5)
        
        url_frame = ttk.Frame(main_frame)
        url_frame.pack(fill="x", pady=5)
        ttk.Label(url_frame, text="访问地址:").pack(side="left")
        
        self.url_label = ttk.Label(url_frame, text="", foreground="#0d6efd", 
                                   font=('Segoe UI', 10, 'underline'), cursor="hand2")
        self.url_label.pack(side="left", padx=5)
        self.url_label.bind("<Button-1>", lambda e: self.open_browser())
        
        log_frame = ttk.Frame(main_frame)
        log_frame.pack(fill="both", expand=True, pady=10)
        ttk.Label(log_frame, text="日志:").pack(anchor="w")
        
        self.log_text = Text(log_frame, height=10, wrap="word", state="disabled")
        self.log_text.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scrollbar.set)
        
        self.add_log(f"HFS 文件管理器 v{APP_VERSION} 已启动")
        self.add_log(f"当前配置: 端口 {self.config['port']}, 目录 {self.config['shared_dir']}")
    
    def update_ip_list(self):
        ips = get_all_local_ips()
        self.ip_text.config(state="normal")
        self.ip_text.delete(1.0, END)
        if ips:
            self.ip_text.insert(END, "、".join(ips))
        else:
            self.ip_text.insert(END, "未检测到网络接口")
        self.ip_text.config(state="disabled")
    
    def browse_dir(self):
        directory = filedialog.askdirectory()
        if directory:
            self.dir_entry.delete(0, END)
            self.dir_entry.insert(0, directory)
    
    def toggle_password_visibility(self):
        self.password_visible = not self.password_visible
        if self.password_visible:
            self.password_entry.config(show="")
            self.password_toggle_btn.config(text="🙈")
        else:
            self.password_entry.config(show="*")
            self.password_toggle_btn.config(text="👁️")
    
    def toggle_admin_password_visibility(self):
        self.admin_password_visible = not self.admin_password_visible
        if self.admin_password_visible:
            self.admin_password_entry.config(show="")
            self.admin_password_toggle_btn.config(text="🙈")
        else:
            self.admin_password_entry.config(show="*")
            self.admin_password_toggle_btn.config(text="👁️")
    
    def add_log(self, message):
        if hasattr(self, 'log_text'):
            self.log_text.config(state="normal")
            self.log_text.insert(END, f"[{self.get_time()}] {message}\n")
            self.log_text.config(state="disabled")
            self.log_text.see(END)
    
    def get_time(self):
        return datetime.datetime.now().strftime("%H:%M:%S")
    
    def start_server(self):
        try:
            port = int(self.port_entry.get())
            shared_dir = self.dir_entry.get().strip()
            password = self.password_entry.get()
            admin_password = self.admin_password_entry.get()
            
            if not shared_dir:
                shared_dir = get_default_dir()
                self.dir_entry.delete(0, END)
                self.dir_entry.insert(0, shared_dir)
            
            if not os.path.exists(shared_dir):
                messagebox.showerror("错误", "指定的目录不存在")
                return
            
            self.config['port'] = port
            self.config['shared_dir'] = shared_dir
            self.save_config()
            
            password_path = get_data_path(PASSWORD_FILE)
            if password:
                with open(password_path, 'w') as f:
                    f.write(hashlib.sha256(password.encode()).hexdigest())
                self.add_log("管理密码已设置")
            else:
                if os.path.exists(password_path):
                    os.remove(password_path)
                    self.add_log("管理密码已清除")
            
            admin_path = get_data_path(ADMIN_PASSWORD_FILE)
            if admin_password:
                with open(admin_path, 'w') as f:
                    f.write(hashlib.sha256(admin_password.encode()).hexdigest())
                self.add_log("管理员密码已设置")
            else:
                if os.path.exists(admin_path):
                    os.remove(admin_path)
                    self.add_log("管理员密码已清除")
            
            # 端口冲突检测
            import app
            if app.is_port_in_use(port):
                new_port = port
                while app.is_port_in_use(new_port):
                    new_port += 1
                msg = f'端口 {port} 已被占用，建议改用端口 {new_port}\n是否将端口改为 {new_port}？'
                if messagebox.askyesno("端口冲突", msg):
                    port = new_port
                    self.port_entry.delete(0, END)
                    self.port_entry.insert(0, str(port))
                    self.config['port'] = port
                    self.save_config()
                else:
                    self.add_log(f"端口 {port} 被占用，等待用户更换端口")
                    return
            
            self.add_log(f"启动服务器: 端口 {port}, 目录 {shared_dir}")

            # 先把静态资源同步到稳定目录，保证运行中不受 %TEMP% 清理影响
            app.prepare_resources()
            resources_dir = app.get_resource_path('templates')
            if not os.path.isdir(resources_dir):
                self.add_log("警告: 前端资源缺失，页面可能无法打开")
            
            app.set_shared_dir(shared_dir)
            
            self.server_thread = threading.Thread(target=self.run_server, args=(port,), daemon=True)
            self.server_thread.start()
            
            self.server_running = True
            self.start_btn.config(state="disabled")
            self.stop_btn.config(state="normal")
            self.open_btn.config(state="normal")
            self.status_label.config(text="运行中", foreground="#198754")
            
            ips = get_all_local_ips()
            if ips:
                self.url = f"http://{ips[0]}:{port}"
            else:
                self.url = f"http://127.0.0.1:{port}"
            self.url_label.config(text=self.url)
            
            self.add_log(f"服务器已启动在 {self.url}")
            if len(ips) > 1:
                self.add_log(f"其他访问地址: {', '.join([f'http://{ip}:{port}' for ip in ips[1:]])}")
            
        except Exception as e:
            self.add_log(f"启动失败: {str(e)}")
            messagebox.showerror("错误", f"启动失败: {str(e)}")
    
    def run_server(self, port):
        try:
            import app
            from werkzeug.serving import make_server
            
            self.server = make_server("0.0.0.0", port, app.app, threaded=True)
            self.server.serve_forever()
        except Exception as e:
            self.add_log(f"服务器异常: {str(e)}")
    
    def stop_server(self):
        if self.server:
            try:
                self.server.shutdown()
                self.server = None
                self.add_log("服务器已停止")
            except Exception as e:
                self.add_log(f"停止服务器时出错: {str(e)}")
        
        self.server_running = False
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.open_btn.config(state="disabled")
        self.status_label.config(text="已停止", foreground="#dc3545")
        self.url_label.config(text="")
    
    def open_browser(self):
        if hasattr(self, 'url') and self.url:
            webbrowser.open(self.url)

if __name__ == "__main__":
    root = Tk()
    app = HFSManager(root)
    root.mainloop()