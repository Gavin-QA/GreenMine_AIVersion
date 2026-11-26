import argparse
import logging
import sys
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from core.browser import ElectronDriver
from core.vision.agent import VisionAgent
from core.action_runner import ActionRunner
from core.explorer_agent import ExplorerAgent
from utils.logger import LoggerManager
from config.settings import settings


def format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h}h {m}m {s}s" if h > 0 else f"{m}m {s}s"


def parse_args():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(description="Electron AI Vision 纯视觉自动化巡检框架")
    parser.add_argument("--case", type=str, help="指定要运行的单一 YAML 用例路径 (例如 test_cases/check_production.yaml)")
    parser.add_argument("--all", action="store_true", help="运行 test_cases 目录下的所有用例")
    parser.add_argument("--ignore-errors", action="store_true", help="全局忽略步骤报错，继续执行后续步骤")
    parser.add_argument("--explore", type=str, help="开启自主探索模式，并指定宏观探索目标")
    parser.add_argument("--tour", "--smoke", dest="tour", nargs="?", const=True, default=False, help="二级菜单全量冒烟巡检模式：可附加自定义质检提示词（例如 --tour '检查白屏与核心卡片'）")
    parser.add_argument("--explore-context", type=str, action="append", help="指定针对探索模式的项目背景知识或交互规则，可多次使用，支持纯文本或文件路径")
    parser.add_argument("--resume-from", type=str, help="指定上一次探索的运行目录（如 reports/runs/explore_xxx 或旧 logs/xxx），以实现断点续传（继承记忆与页面架构树）")
    parser.add_argument("--reset-memory", "--clean-memory", action="store_true", help="清空当前应用的长期拓扑树记忆，重置为纯净菜单骨架后全新从零探索")
    parser.add_argument("--reexplore", type=str, nargs="?", const="auto", help="强制重新探索指定模块（即使已在架构树中存在）。可指定模块名（如 智能通风），若不带参数则自动从 --explore 提示词中提取")
    parser.add_argument("--max-steps", type=int, default=20, help="自主探索的最大步数限制（默认: 20）")
    parser.add_argument("--max-times", type=int, default=10, help="自主探索的最大时间限制(分钟，默认: 10)")
    parser.add_argument("--start-delay", type=float, default=getattr(settings, "start_delay", 15.0), help="启动应用后的等待时间(秒)，确保引擎和UI完全加载（默认从 config.yaml 读取）")
    parser.add_argument("--wait-ready", type=str, help="【智能视觉等待】指定自然语言条件，持续轮询截屏直到满足条件")
    parser.add_argument("--wait-timeout", type=float, default=60.0, help="智能视觉等待的最大超时时间(秒) (默认: 60.0)")
    parser.add_argument("--ignore-env-check", action="store_true", help="忽略 Launcher 客户端环境前置校验，即使环境不匹配也强制执行")
    parser.add_argument("--no-perf", action="store_true", help="禁用 CLI 伴生全栈性能探针守护 (默认自动开启)")
    parser.add_argument("--perf-interval", type=float, default=None, help="覆盖 CLI 性能探针采样心跳间隔(秒)")
    return parser.parse_args()


def collect_yaml_cases(args, logger: logging.Logger) -> list:
    """收集并去重待执行的 YAML 用例"""
    if args.explore or getattr(args, "tour", False):
        return []

    if not args.case and not args.all:
        logger.error("请通过 --case 或 --all 指定用例，或使用 --explore 开启探索模式。查看 --help 获取帮助。")
        sys.exit(1)

    cases_to_run = []
    if args.case:
        cases_to_run.append(args.case)
    if args.all:
        cases_dir = Path("test_cases")
        if cases_dir.exists():
            for p in cases_dir.glob("*.yaml"):
                if p.is_file() and p.stat().st_size > 0:
                    cases_to_run.append(str(p))
                else:
                    logger.warning(f"⚠️ 跳过无效空用例文件 (0字节): {p.name}")
        else:
            logger.error("未找到 test_cases 目录！")
            sys.exit(1)

    return list(dict.fromkeys(cases_to_run))


def perform_visual_wait(driver: ElectronDriver, vision_agent: VisionAgent, prompt: str, timeout: float, logger: logging.Logger):
    """执行全局智能视觉等待，确保应用界面完全就绪"""
    logger.info("=" * 50)
    logger.info(f"👀 启动智能视觉等待: {prompt}")
    logger.info("=" * 50)
    
    start_t = time.time()
    attempt = 1
    while True:
        elapsed = time.time() - start_t
        if elapsed > timeout:
            logger.error(f"❌ 智能视觉等待超时 ({timeout}s)！")
            sys.exit(1)
        
        b64_img = driver.capture_screenshot_base64()
        passed, _ = vision_agent.check_assertion(prompt, b64_img)
        if passed:
            logger.info(f"✅ 视觉条件满足，画面已就绪 (耗时: {elapsed:.1f}s)！")
            break
        
        logger.info(f"🔄 画面尚未就绪，4秒后重试 (第 {attempt} 次检测)...")
        time.sleep(4.0)
        attempt += 1


def extract_target_module(prompt: str) -> Optional[str]:
    """从提示词中智能匹配已知的一级或二级业务模块名称"""
    if not prompt:
        return None
    try:
        from core.explorer_agent.page_map_builder import PageMapBuilder
        base_tree = PageMapBuilder.parse_base_rules()
        
        all_l2 = []
        all_l1 = list(base_tree.keys())
        for l2_dict in base_tree.values():
            all_l2.extend(list(l2_dict.keys()))
            
        # 优先匹配二级业务菜单（颗粒度更细，如“智能通风”、“采掘设备”）
        for l2 in sorted(all_l2, key=len, reverse=True):
            if l2 in prompt:
                return l2
                
        # 次优匹配一级主模块（如“智控管理”）
        for l1 in sorted(all_l1, key=len, reverse=True):
            if l1 in prompt:
                return l1
    except Exception as e:
        logging.getLogger("main").warning(f"从提示词解析目标模块失败: {e}")
        
    return None


def run_explore_mode(driver: ElectronDriver, vision_agent: VisionAgent, args):
    """运行自主探索模式"""
    LoggerManager().switch_file_handler("explorer")
    explorer = ExplorerAgent(driver, vision_agent)
    
    # 解析并拼接探索模式的先验知识 (若未指定，默认自动挂载当前激活应用的 rules_file)
    context_str = ""
    if args.explore_context:
        contexts = []
        for ctx in args.explore_context:
            ctx_path = Path(ctx)
            if ctx_path.is_file():
                try:
                    contexts.append(ctx_path.read_text(encoding="utf-8").strip())
                except Exception as e:
                    logging.getLogger("main").error(f"读取 context 文件失败: {ctx} ({e})")
            else:
                contexts.append(ctx.strip())
        context_str = "\n".join(contexts)
    else:
        # 自动加载当前激活应用的 rules_file
        rules_path_str = getattr(settings, "rules_file", None)
        active_app = getattr(settings, "active_app", "")
        default_rules = Path(rules_path_str) if rules_path_str else (Path("docs") / f"explore_rules_{active_app}.md")
        if not default_rules.exists() and active_app:
            default_rules = Path("docs") / f"explore_rules_{active_app}.md"
        if default_rules.exists():
            try:
                context_str = default_rules.read_text(encoding="utf-8").strip()
                logging.getLogger("main").info(f"📘 [Context] 已自动挂载当前被测软件业务规则库: {default_rules}")
            except Exception as e:
                logging.getLogger("main").warning(f"读取规则库失败: {e}")
        
    reexplore_module = None
    # 1. 显式传入了 --reexplore 参数
    if getattr(args, "reexplore", None):
        if args.reexplore != "auto":
            reexplore_module = args.reexplore.strip()
        else:
            reexplore_module = extract_target_module(args.explore)
    # 2. 虽未传 --reexplore，但 explore 文本中含有重新探索自然语言意图
    elif args.explore and any(k in args.explore for k in ["重新", "重探", "再次", "重做", "重跑"]):
        reexplore_module = extract_target_module(args.explore)

    if reexplore_module:
        logging.getLogger("main").info(f"🎯 [Re-explore] 识别到模块重探需求，锁定目标模块: 【{reexplore_module}】")

    start_time = datetime.now()
    
    stats = explorer.start_exploration(
        objective=args.explore,
        max_steps=args.max_steps,
        max_time_mins=args.max_times,
        context=context_str,
        resume_from=args.resume_from,
        reexplore_module=reexplore_module
    ) or {}
    
    end_time = datetime.now()
    duration = (end_time - start_time).total_seconds()
    p_steps = stats.get("planner_steps", 0)
    w_steps = stats.get("worker_steps", 0)
    logging.getLogger("main").info(
        f"⏳ 任务执行统计 | 起始时间: {start_time.strftime('%Y-%m-%d %H:%M:%S')} | "
        f"结束时间: {end_time.strftime('%Y-%m-%d %H:%M:%S')} | "
        f"实际耗时: {format_duration(duration)} | "
        f"🧠 Planner 规划: {p_steps} 轮 | "
        f"🎯 Worker 执行: {w_steps}/{args.max_steps} 步"
    )


def run_smoke_tour_mode(driver: ElectronDriver, vision_agent: VisionAgent, args):
    """运行二级业务菜单全量冒烟巡检模式"""
    LoggerManager().switch_file_handler("smoke_tour")
    explorer = ExplorerAgent(driver, vision_agent)
    
    # 自动加载先验规则（优先使用命令行指定的 context，默认自动加载 docs/explore_rules.md）
    context_str = ""
    if args.explore_context:
        contexts = []
        for ctx in args.explore_context:
            ctx_path = Path(ctx)
            if ctx_path.is_file():
                try:
                    contexts.append(ctx_path.read_text(encoding="utf-8").strip())
                except Exception as e:
                    logging.getLogger("main").error(f"读取 context 文件失败: {ctx} ({e})")
            else:
                contexts.append(ctx.strip())
        context_str = "\n".join(contexts)
    else:
        rules_path_str = getattr(settings, "rules_file", None)
        active_app = getattr(settings, "active_app", "")
        default_rules = Path(rules_path_str) if rules_path_str else (Path("docs") / f"explore_rules_{active_app}.md")
        if not default_rules.exists() and active_app:
            default_rules = Path("docs") / f"explore_rules_{active_app}.md"
        if default_rules.exists():
            try:
                context_str = default_rules.read_text(encoding="utf-8").strip()
                logging.getLogger("main").info(f"📘 [Smoke] 已自动挂载当前被测软件业务规则库: {default_rules}")
            except Exception:
                pass
            
    start_time = datetime.now()
    
    # 提取冒烟巡检质检提示词 (支持 --tour "提示词" 或后台透传的 --explore "提示词")
    smoke_prompt = (args.tour if isinstance(args.tour, str) else "") or args.explore or ""
    if smoke_prompt:
        logging.getLogger("main").info(f"🎯 [Smoke Prompt] 收到自定义冒烟体检准则:\n{smoke_prompt}")
            
    explorer.start_smoke_tour(context=context_str, prompt=smoke_prompt)
    
    end_time = datetime.now()
    duration = (end_time - start_time).total_seconds()
    logging.getLogger("main").info(f"⏳ 任务执行统计 | 起始时间: {start_time.strftime('%Y-%m-%d %H:%M:%S')} | 结束时间: {end_time.strftime('%Y-%m-%d %H:%M:%S')} | 实际耗时: {format_duration(duration)}")


def run_yaml_mode(driver: ElectronDriver, vision_agent: VisionAgent, cases_to_run: list, args, logger: logging.Logger):
    """运行确定性用例模式"""
    runner = ActionRunner(driver, vision_agent)
    success_count = 0
    
    start_time = datetime.now()
    
    for idx, case_path in enumerate(cases_to_run, 1):
        case_name = Path(case_path).stem
        LoggerManager().switch_file_handler(case_name)
        logger.info(f"\n[{idx}/{len(cases_to_run)}] 准备执行用例: {case_path}")
        
        try:
            runner.run_yaml_case(case_path, global_ignore_errors=args.ignore_errors)
            success_count += 1
        except Exception as e:
            logger.error(f"❌ 运行用例 {case_path} 失败: {e}")
            
    end_time = datetime.now()
    duration = (end_time - start_time).total_seconds()
    
    logger.info("=" * 60)
    logger.info(f"🎯 巡检报告: 总计 {len(cases_to_run)} | 成功 {success_count} | 失败 {len(cases_to_run) - success_count}")
    logger.info(f"⏳ 任务执行统计 | 起始时间: {start_time.strftime('%Y-%m-%d %H:%M:%S')} | 结束时间: {end_time.strftime('%Y-%m-%d %H:%M:%S')} | 实际耗时: {format_duration(duration)}")
    logger.info("=" * 60)
    
    try:
        from utils.report_generator import ReportGenerator
        from utils.paths import get_run_dir
        
        # 导出接口大盘供报告渲染
        api_file = get_run_dir() / "api_registry.json"
        try:
            driver.dump_api_registry(str(api_file))
        except Exception as api_err:
            logger.warning(f"⚠️ 导出接口大盘异常: {api_err}")
            
        ReportGenerator(get_run_dir()).export_summary_json(
            status="completed" if success_count == len(cases_to_run) else "failed"
        )
    except Exception as e:
        logger.error(f"❌ 导出 YAML 测试概览失败: {e}")

    if success_count < len(cases_to_run):
        sys.exit(1)


def main():
    args = parse_args()

    # 隔离不同模式的运行日志目录
    if getattr(args, "tour", False):
        os.environ["REPORT_RUN_ID"] = "smoke_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    elif args.explore:
        os.environ["REPORT_RUN_ID"] = "explore_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    else:
        os.environ["REPORT_RUN_ID"] = "yaml_" + datetime.now().strftime("%Y%m%d_%H%M%S")

    # 初始化全局日志
    logger_manager = LoggerManager()
    logger_manager.switch_file_handler("startup")
    logger = logger_manager.logger
    logger.name = "main"

    # 应用性能探针 CLI 动态覆盖参数
    if getattr(args, "no_perf", False):
        settings.perf_monitor_enabled = False
        logger.info("🛑 [CLI] 已由命令行参数 --no-perf 显式禁用性能监控探针")
    elif getattr(args, "perf_interval", None) is not None and args.perf_interval > 0:
        settings.perf_heartbeat_interval = float(args.perf_interval)
        logger.info(f"⚙️ [CLI] 性能探针心跳间隔已动态设置为: {args.perf_interval}s")

    # 处理一键重置长期记忆指令 (--reset-memory / --clean-memory)
    if getattr(args, "reset_memory", False):
        from core.explorer_agent.page_map_builder import PageMapBuilder
        logger.info("🧹 收到 --reset-memory 指令，正在自动留存快照并彻底清空长期拓扑树记忆...")
        PageMapBuilder.reset_global_memory()
        logger.info("✅ [Reset-Memory] 长期拓扑树记忆已成功重置为纯净基准骨架！")
        if not args.explore and not args.case and not args.all and not getattr(args, "tour", False):
            logger.info("🎯 记忆重置任务已完成，程序正常退出。")
            sys.exit(0)

    cases_to_run = collect_yaml_cases(args, logger)
    if not cases_to_run and not args.explore and not getattr(args, "tour", False):
        logger.warning("没有找到可执行的用例文件。查看 --help 获取帮助。")
        sys.exit(0)

    if getattr(args, "tour", False):
        mode_name = "全量二级业务菜单冒烟巡检 (Smoke Tour)"
    elif args.explore:
        mode_name = "自主探索"
    else:
        mode_name = f"YAML 用例 (共 {len(cases_to_run)} 个)"
    logger.info(f"🚀 初始化 Electron 视觉巡检引擎 | 模式: {mode_name}")

    # 动态应用 CLI 全栈性能监控探针参数
    if getattr(args, "no_perf", False):
        settings.perf_monitor_enabled = False
        logger.info("🛑 收到 --no-perf 参数，已禁用 CLI 伴生性能监控守护。")
    if getattr(args, "perf_interval", None) is not None:
        settings.perf_heartbeat_interval = float(args.perf_interval)
        logger.info(f"⏱️ 性能采样心跳间隔重置为: {settings.perf_heartbeat_interval} 秒")
    
    # 0. 执行客户端前置环境准入巡检 (Pre-flight Environment Check)
    from utils.env_checker import check_launcher_environment
    if not check_launcher_environment(settings, ignore_check=getattr(args, "ignore_env_check", False), custom_logger=logger):
        sys.exit(1)

    vision_agent = VisionAgent()
    
    with ElectronDriver() as driver:
        # 底层就绪后，做基本的物理等待
        logger.info(f"等待客户端应用界面初步缓冲 ({args.start_delay}秒)...")
        driver.wait(args.start_delay)
        
        # 智能视觉等待（如果指定）
        if args.wait_ready:
            perform_visual_wait(driver, vision_agent, args.wait_ready, args.wait_timeout, logger)

        # 路由到对应的执行引擎
        if getattr(args, "tour", False):
            run_smoke_tour_mode(driver, vision_agent, args)
        elif args.explore:
            run_explore_mode(driver, vision_agent, args)
        else:
            run_yaml_mode(driver, vision_agent, cases_to_run, args, logger)


if __name__ == "__main__":
    main()
