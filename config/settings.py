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
        self.load()

    def load(self):
        """加载/重新加载配置"""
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
        self.stall_timeout: float = float(os.getenv("TASK_STALL_TIMEOUT") or explorer_cfg.get("stall_timeout", 1200.0))
        self.hard_timeout_grace: float = float(os.getenv("TASK_HARD_TIMEOUT_GRACE") or explorer_cfg.get("hard_timeout_grace", 300.0))
        self.max_auto_resume_retries: int = int(os.getenv("MAX_AUTO_RESUME_RETRIES") or explorer_cfg.get("max_auto_resume_retries", 2))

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

    def reload(self):
        """重新加载配置（支持热更新生效）"""
        self.load()
        return self

    def _update_active_app_in_place(self, clean_key: str) -> bool:
        """仅原位替换 config.yaml 中的 active_app 行，100% 保留全文注释与排版"""
        config_path = PROJECT_ROOT / "config.yaml"
        if not config_path.exists():
            return False
        try:
            text = config_path.read_text(encoding="utf-8")
            pattern = re.compile(r'^(active_app\s*:\s*)(["\']?)[^#\r\n"\']*\2([ \t]*(?:#[^\r\n]*)?)$', re.MULTILINE)
            if not pattern.search(text):
                return False
            new_text = pattern.sub(rf'\g<1>"{clean_key}"\g<3>', text, count=1)
            tmp_path = PROJECT_ROOT / "config.yaml.tmp"
            tmp_path.write_text(new_text, encoding="utf-8")
            os.replace(tmp_path, config_path)
            return True
        except Exception:
            return False

    def _save_yaml_config(self) -> bool:
        """原子级安全持久化写回 config.yaml 文件（优先使用 ruamel.yaml 无损保留注释）"""
        config_path = PROJECT_ROOT / "config.yaml"
        tmp_path = PROJECT_ROOT / "config.yaml.tmp"
        try:
            # 1. 优先尝试 ruamel.yaml 往返写回，保留全部中文注释
            wrote_with_ruamel = False
            try:
                from ruamel.yaml import YAML  # type: ignore

                ryaml = YAML()
                ryaml.preserve_quotes = True
                ryaml.indent(mapping=2, sequence=4, offset=2)
                if config_path.exists():
                    with open(config_path, "r", encoding="utf-8") as rf:
                        doc = ryaml.load(rf) or {}
                else:
                    doc = {}

                def _sync_map(target, source):
                    for k in list(target.keys()):
                        if k not in source:
                            del target[k]
                    for k, v in source.items():
                        if isinstance(v, dict) and isinstance(target.get(k), dict):
                            _sync_map(target[k], v)
                        else:
                            target[k] = v

                _sync_map(doc, self._yaml_config)
                with open(tmp_path, "w", encoding="utf-8") as wf:
                    ryaml.dump(doc, wf)
                wrote_with_ruamel = True
            except ImportError:
                wrote_with_ruamel = False

            # 2. 未安装 ruamel.yaml 时回退标准 PyYAML 序列化
            if not wrote_with_ruamel:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    yaml.dump(
                        self._yaml_config,
                        f,
                        allow_unicode=True,
                        sort_keys=False,
                        default_flow_style=False,
                        indent=2,
                    )

            # 3. 原子重命名替换
            if tmp_path.exists():
                os.replace(tmp_path, config_path)
            return True
        except Exception as e:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            raise RuntimeError(f"保存 config.yaml 异常: {e}")

    def upsert_app(self, app_key: str, app_data: dict, set_as_active: bool = False) -> dict:
        """新增或更新指定矿山应用配置，并原子持久化到 config.yaml"""
        clean_key = str(app_key or "").strip().lower()
        if not clean_key or not re.match(r"^[a-z0-9_-]+$", clean_key):
            raise ValueError(f"应用代号 '{clean_key}' 不合法，必须由小写字母、数字、下划线或连字符组成")

        if "apps" not in self._yaml_config or not isinstance(self._yaml_config["apps"], dict):
            self._yaml_config["apps"] = {}

        # 整理入库数据结构，清洗字段与默认值
        target_cfg = dict(app_data)
        if "key" in target_cfg:
            target_cfg.pop("key", None)

        # 默认探索规则文件
        if not target_cfg.get("rules_file"):
            target_cfg["rules_file"] = f"docs/explore_rules_{clean_key}.md"

        # 自动初始化配套探索规则模板文件
        rules_path = PROJECT_ROOT / target_cfg["rules_file"]
        if not rules_path.exists():
            try:
                rules_path.parent.mkdir(parents=True, exist_ok=True)
                rules_content = f"""# {target_cfg.get('name', clean_key)} 矿山大屏业务规则与探索上下文

## 1. 核心定位与技术架构
- **系统代号**: `{clean_key}`
- **全称**: {target_cfg.get('name', clean_key)}
- **3D渲染架构**: {target_cfg.get('engine_type', 'ue5').upper()}
- **说明**: {target_cfg.get('desc', '矿山数字孪生大屏系统')}

## 2. 核心导航与业务菜单
- 顶部导航栏包含当前大屏的核心业务模块。
- 探索时需逐个一级菜单及其下属二级页面进行健康巡检。

## 3. 页面断言与交互禁令
- 禁止点击“折叠/隐藏”侧边面板；
- 严禁单方面刷新网页破坏 3D 渲染推流；
- 检查是否存在白屏、大面积黑色缺失、控制台致命 JS 报错。
"""
                rules_path.write_text(rules_content, encoding="utf-8")
            except Exception as e_rules:
                print(f"Warning: 自动创建规则文件失败: {e_rules}")

        self._yaml_config["apps"][clean_key] = target_cfg

        if set_as_active:
            self._yaml_config["active_app"] = clean_key

        self._save_yaml_config()
        self.reload()
        return self.get_app_config(clean_key)

    def delete_app(self, app_key: str) -> bool:
        """删除指定矿山应用配置，如果删除了当前激活应用则自动回退到第一个可用应用"""
        clean_key = str(app_key or "").strip().lower()
        apps_dict = self._yaml_config.get("apps", {})
        if clean_key not in apps_dict:
            raise KeyError(f"未找到项目 '{clean_key}'")

        if len(apps_dict) <= 1:
            raise ValueError("系统至少需要保留一个生效矿山应用，禁止清空所有项目！")

        del self._yaml_config["apps"][clean_key]

        # 若当前激活应用被删，自动重定向至剩余的首个应用
        if self._yaml_config.get("active_app") == clean_key:
            remaining_keys = list(self._yaml_config["apps"].keys())
            self._yaml_config["active_app"] = remaining_keys[0]

        self._save_yaml_config()
        self.reload()
        return True

    def set_active_app(self, app_key: str) -> bool:
        """设置全局默认激活矿山应用代号"""
        clean_key = str(app_key or "").strip().lower()
        apps_dict = self._yaml_config.get("apps", {})
        if clean_key not in apps_dict:
            raise KeyError(f"项目 '{clean_key}' 不存在，无法设为默认激活项目")

        self._yaml_config["active_app"] = clean_key
        if not self._update_active_app_in_place(clean_key):
            self._save_yaml_config()
        self.reload()
        return True


settings = Settings()

