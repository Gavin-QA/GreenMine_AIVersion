from typing import Optional, Dict, Any
"""
settings.py — 读取环境变量及 .env 配置文件

统一集中管理寨湾大屏 UI 自动化测试框架的所有配置项，
包含 Electron 启动参数、CDP 调试端口、日志设置及报告生成元数据。
"""
import os
import re
from pathlib import Path
from dotenv import load_dotenv
import yaml

# 加载 .env 环境变量文件
load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent

class Settings:
    """自动化测试配置类（全局单一事实源）"""

    def __init__(self):
        # 1. 解析全局 config.yaml
        config_path = PROJECT_ROOT / "config.yaml"
        self._yaml_config = {}
        if config_path.exists():
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    self._yaml_config = yaml.safe_load(f) or {}
            except Exception as e:
                print(f"Warning: 读取 config.yaml 失败: {e}")

        # 2. 解析被测应用配置 (支持多应用切换 active_app + apps，同时完全向后兼容原有 app 节点与注释法)
        active_app_key = os.getenv("ACTIVE_APP") or self._yaml_config.get("active_app")
        apps_dict = self._yaml_config.get("apps", {})

        if active_app_key and active_app_key in apps_dict:
            app_cfg = apps_dict[active_app_key]
        elif "app" in self._yaml_config:
            app_cfg = self._yaml_config.get("app", {})
        elif apps_dict:
            active_app_key = next(iter(apps_dict.keys()))
            app_cfg = apps_dict[active_app_key]
        else:
            app_cfg = {}

        self.active_app: str = active_app_key or "default"
        self.apps: dict = apps_dict
        llm_cfg = self._yaml_config.get("llm", {})

        # 核心应用与调试配置（优先 .env，其次 yaml）
        self.app_path: str = os.getenv("APP_PATH") or app_cfg.get("exe_path", "")
        
        # 端口可以从 yaml 拿，环境变量优先级更高
        env_cdp_port = os.getenv("CDP_PORT")
        self.cdp_port: int = int(env_cdp_port) if env_cdp_port else int(app_cfg.get("debug_port", 9222))

        # 别名/兼容性映射
        self.client_path: str = self.app_path
        self.target_name: str = self.app_path
        self.debug_port: int = self.cdp_port
        
        # 视口配置
        viewport_cfg = app_cfg.get("viewport", {})
        self.default_width: int = viewport_cfg.get("width", 2560)
        self.default_height: int = viewport_cfg.get("height", 1440)
        self.device_pixel_ratio: float = viewport_cfg.get("device_pixel_ratio", 1.5)

        # 3. LLM 模型配置（优先 .env 保护敏感信息，其次 yaml）
        self.llm_provider: str = os.getenv("LLM_PROVIDER") or llm_cfg.get("provider", "openai")
        self.llm_api_key: str = os.getenv("LLM_API_KEY") or llm_cfg.get("api_key", "")
        self.llm_base_url: str = os.getenv("LLM_BASE_URL") or llm_cfg.get("base_url", "https://api.deepseek.com/v1")
        self.llm_model: str = os.getenv("LLM_MODEL") or llm_cfg.get("model", "deepseek-v4-flash-vision-exp")
        self.llm_bug_analysis_model: str = os.getenv("LLM_BUG_ANALYSIS_MODEL") or llm_cfg.get("bug_analysis_model") or self.llm_model
        self.llm_timeout: float = float(os.getenv("LLM_TIMEOUT") or llm_cfg.get("timeout", 60.0))
        self.llm_temperature: float = float(os.getenv("LLM_TEMPERATURE") or llm_cfg.get("temperature", 0.1))

        # 4. 测试账号配置
        self.test_username: str = os.getenv("TEST_USERNAME", "")
        self.test_password: str = os.getenv("TEST_PASSWORD", "")
        self.test_account: str = self.test_username

        # 5. Electron 启动与运行参数
        self.headless: bool = os.getenv("HEADLESS", "false").lower() == "true"
        self.attach_existing: bool = os.getenv("ATTACH_EXISTING", "false").lower() == "true"
        self.launch_args: list = []

        # 6. 3D 渲染引擎、UE 伴生进程与页面跳转健康探测配置
        default_ue_name = f"{self.active_app}.exe" if self.active_app and self.active_app != "default" else "app.exe"
        env_ue_name = os.getenv("UE_PROCESS_NAME")
        if env_ue_name is not None:
            self.ue_process_name: str = env_ue_name.strip()
        elif "ue_process_name" in app_cfg:
            self.ue_process_name = str(app_cfg.get("ue_process_name") or "").strip()
        else:
            self.ue_process_name = default_ue_name

        default_engine = "ue5" if self.ue_process_name else "webgl"
        self.engine_type: str = (os.getenv("ENGINE_TYPE") or app_cfg.get("engine_type") or default_engine).strip().lower()
        default_orbit_btn = "left" if self.engine_type == "webgl" else "right"
        self.orbit_mouse_button: str = (os.getenv("ORBIT_MOUSE_BUTTON") or app_cfg.get("orbit_mouse_button") or default_orbit_btn).strip().lower()

        env_exp_url = os.getenv("EXPECTED_PAGE_URL")
        if env_exp_url is not None:
            self.expected_page_url: str = env_exp_url
        elif "expected_page_url" in app_cfg:
            self.expected_page_url = str(app_cfg.get("expected_page_url") or "")
        else:
            self.expected_page_url = "main.html"

        env_exp_title = os.getenv("EXPECTED_PAGE_TITLE")
        if env_exp_title is not None:
            self.expected_page_title: str = env_exp_title
        elif "expected_page_title" in app_cfg:
            self.expected_page_title = str(app_cfg.get("expected_page_title") or "")
        else:
            self.expected_page_title = "主界面"

        self.startup_timeout: float = float(os.getenv("STARTUP_TIMEOUT") or app_cfg.get("startup_timeout", 40.0))
        self.start_delay: float = float(os.getenv("START_DELAY") or app_cfg.get("start_delay", 15.0))
        self.no_proxy: str = os.getenv("NO_PROXY") or app_cfg.get("no_proxy", "127.0.0.1,localhost,192.168.1.97,221.234.48.197,::1")
        default_rules = f"docs/explore_rules_{self.active_app}.md" if self.active_app and self.active_app != "default" else "docs/explore_rules.md"
        self.rules_file: str = os.getenv("RULES_FILE") or app_cfg.get("rules_file", default_rules)
        self.env_check_cfg: dict = app_cfg.get("env_check", {})

        # 7. 探索模式与大模型微调配置
        explorer_cfg = self._yaml_config.get("explorer", {})
        self.max_planner_failures: int = int(os.getenv("MAX_PLANNER_FAILURES") or explorer_cfg.get("max_planner_failures", 8))
        self.llm_max_tokens: int = int(os.getenv("LLM_MAX_TOKENS") or explorer_cfg.get("max_tokens", 1024))
        self.llm_max_retries: int = int(os.getenv("LLM_MAX_RETRIES") or explorer_cfg.get("max_retries", 3))
        self.step_timeout: float = float(os.getenv("STEP_TIMEOUT") or explorer_cfg.get("step_timeout", 90.0))
        self.oom_kill_enabled: bool = os.getenv("OOM_KILL_ENABLED", "false").lower() == "true" if os.getenv("OOM_KILL_ENABLED") else bool(explorer_cfg.get("oom_kill_enabled", False))

        # 7.1 全景性能监控与 CLI 探针配置
        perf_cfg = self._yaml_config.get("performance_monitor", {})
        self.perf_monitor_enabled: bool = os.getenv("PERF_MONITOR_ENABLED", "true").lower() == "true" if os.getenv("PERF_MONITOR_ENABLED") else bool(perf_cfg.get("enabled", True))
        self.perf_heartbeat_interval: float = float(os.getenv("PERF_HEARTBEAT_INTERVAL") or perf_cfg.get("heartbeat_interval", 5.0))
        self.perf_record_gpu: bool = os.getenv("PERF_RECORD_GPU", "true").lower() == "true" if os.getenv("PERF_RECORD_GPU") else bool(perf_cfg.get("record_gpu", True))
        self.perf_max_points: int = int(os.getenv("PERF_MAX_POINTS") or perf_cfg.get("max_points", 3000))

        # 8. 日志与报告配置
        self.log_level: str = os.getenv("LOG_LEVEL", "INFO")
        self.log_to_console: bool = os.getenv("LOG_TO_CONSOLE", "true").lower() == "true"
        self.log_to_file: bool = os.getenv("LOG_TO_FILE", "true").lower() == "true"
        self.log_file_path: str = os.getenv("LOG_FILE_PATH", "reports/runs/pytest_execution.log")
        self.screenshot_on_failure: bool = os.getenv("SCREENSHOT_ON_FAILURE", "true").lower() == "true"

        # 9. 禅道缺陷管理系统配置 (全局服务器连接与账号)
        zentao_cfg = self._yaml_config.get("zentao", {})
        self.zentao_url: str = os.getenv("ZENTAO_URL") or zentao_cfg.get("url", "http://192.140.163.129:8080")
        self.zentao_account: str = os.getenv("ZENTAO_ACCOUNT") or zentao_cfg.get("account", "guoxiaoqi")
        self.zentao_password: str = os.getenv("ZENTAO_PASSWORD") or zentao_cfg.get("password", "")

        # 默认归属优先回退到当前活跃应用专有配置中定义的三元组
        active_app_cfg = self.get_app_config(self.active_app)
        self.zentao_default_product_id: int = int(os.getenv("ZENTAO_DEFAULT_PRODUCT_ID") or zentao_cfg.get("default_product_id") or active_app_cfg.get("zentao_product_id", 11))
        self.zentao_default_project_id: int = int(os.getenv("ZENTAO_DEFAULT_PROJECT_ID") or zentao_cfg.get("default_project_id") or active_app_cfg.get("zentao_project_id", 26))
        self.zentao_default_execution_id: int = int(os.getenv("ZENTAO_DEFAULT_EXECUTION_ID") or zentao_cfg.get("default_execution_id") or active_app_cfg.get("zentao_execution_id", 30))

    def get_app_config(self, app_key: str) -> dict:
        """获取指定应用的专有配置字典"""
        return self._yaml_config.get("apps", {}).get(app_key, {}) or {}

    def get_app_keys(self) -> list:
        """获取全部已配置的应用代号列表 (保持 config.yaml 顺序)"""
        keys = list((self._yaml_config.get("apps", {}) or {}).keys())
        return keys or ["zhaiwan", "liwutong", "tianrui", "honglin", "yulinxi"]

    def get_app_engine_type(self, app_key: Optional[str] = None) -> str:
        """获取指定应用的 3D 渲染引擎类型 ('ue5' 或 'webgl')"""
        target = app_key or self.active_app
        cfg = self.get_app_config(target)
        if cfg.get("engine_type"):
            return str(cfg["engine_type"]).strip().lower()
        if "ue_process_name" in cfg:
            return "ue5" if str(cfg.get("ue_process_name") or "").strip() else "webgl"
        return "ue5"

    def get_app_display_name(self, app_key: str) -> str:
        """获取指定应用的中文展示名称（如 '宏磷矿山'）"""
        fallback_names = {
            "zhaiwan": "寨湾矿山",
            "liwutong": "里伍铜矿山",
            "tianrui": "四川天瑞",
            "honglin": "宏磷矿山",
            "yulinxi": "鱼林溪矿山",
        }
        cfg = self.get_app_config(app_key)
        raw_name = str(cfg.get("name") or cfg.get("title") or "").strip()
        if raw_name:
            cleaned = re.sub(r"\s*[\(（][^\)）]*[\)）]\s*$", "", raw_name).strip()
            return cleaned or raw_name
        return fallback_names.get(app_key, app_key)

    def get_app_short_name(self, app_key: str) -> str:
        """获取指定应用的简称（如 '宏磷'、'鱼林溪'）"""
        fallback_short = {
            "zhaiwan": "寨湾",
            "liwutong": "里伍铜",
            "tianrui": "天瑞",
            "honglin": "宏磷",
            "yulinxi": "鱼林溪",
        }
        cfg = self.get_app_config(app_key)
        if cfg.get("short_name"):
            return str(cfg["short_name"]).strip()
        if app_key in fallback_short:
            return fallback_short[app_key]
        disp = self.get_app_display_name(app_key)
        return re.sub(r"矿山.*$", "", disp).strip() or disp

    def get_app_name_map(self) -> Dict[str, str]:
        """获取全部应用的 {key: 中文全称} 映射字典"""
        return {k: self.get_app_display_name(k) for k in self.get_app_keys()}

    def get_app_short_name_map(self) -> Dict[str, str]:
        """获取全部应用的 {key: 中文简称} 映射字典"""
        return {k: self.get_app_short_name(k) for k in self.get_app_keys()}

    def get_app_catalog(self) -> list:
        """生成供前端和接口使用的标准化应用目录列表"""
        catalog = []
        for k in self.get_app_keys():
            cfg = self.get_app_config(k)
            full_name = str(cfg.get("name") or self.get_app_display_name(k))
            catalog.append({
                "key": str(k),
                "name": full_name,
                "short_name": self.get_app_short_name(k),
                "desc": str(cfg.get("desc") or ""),
                "engine_type": self.get_app_engine_type(k),
            })
        return catalog

    def get_all_launcher_exes(self) -> list:
        """提取所有已配置应用的 Electron Launcher 可执行文件名列表 (去重)"""
        exes = []
        for k in self.get_app_keys():
            cfg = self.get_app_config(k)
            exe_path = str(cfg.get("exe_path") or "").strip()
            if exe_path:
                exes.append(os.path.basename(exe_path))
            else:
                exes.append(f"se-launcher-{k}.exe")
        if "se-launcher.exe" not in exes:
            exes.append("se-launcher.exe")
        return list(dict.fromkeys(exes))

    def get_all_ue_process_names(self) -> list:
        """提取所有已配置应用的非空伴生 UE 进程名列表 (去重)"""
        names = []
        for k in self.get_app_keys():
            cfg = self.get_app_config(k)
            if "ue_process_name" in cfg:
                ue_name = str(cfg.get("ue_process_name") or "").strip()
            else:
                ue_name = f"{k}.exe"
            if ue_name:
                names.append(ue_name)
        return list(dict.fromkeys(names))

    def get_zentao_app_mapping(self, app_key: Optional[str] = None) -> dict:
        """根据应用代号获取其绑定的禅道产品/项目/迭代三元组"""
        target_app = app_key or self.active_app or "zhaiwan"
        app_cfg = self.get_app_config(target_app)
        return {
            "product_id": int(app_cfg.get("zentao_product_id") or 11),
            "project_id": int(app_cfg.get("zentao_project_id") or 0),
            "execution_id": int(app_cfg.get("zentao_execution_id") or 0)
        }


settings = Settings()

