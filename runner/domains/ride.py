"""腾讯打车的 Runner 配置。

Iris 不经 MCP 调打车：它运行技能目录里的桥接脚本，脚本把腾讯出行的地址写死在代码里
（tms_takecar.DEFAULT_API_BASE），设环境变量没用。所以让 Iris 连上一局，做法是“复制技能目录”：
1. 把 Iris 的整个技能目录复制到本局目录，在复制件的桥接脚本里，紧跟 import tms_takecar_api as api
   插入几行：地址换成沙箱的本局入口、只允许访问沙箱、不走系统代理；原件不动。
2. 启动 Iris 时用 IRIS_SKILLS_DIR 指向复制件，并注入本局令牌、数据目录、常住城市和 Python 解释器。
3. 常用地址等只存在 Iris 本机（数据目录下 accounts/<令牌的 SHA-256>/），开局前按账户文件写好，
   关局前由 collect_local() 读回。

技能目录的来源：IRIS_SKILLS_SOURCE，没设时取 IRIS_REGRESSION_REPO（默认 ../Iris）下的 skills，
相对路径按沙箱仓库根目录算。它必须和实际运行的 Iris 是同一个版本。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

from sandbox.domains.registry import manifest_for

ROOT = Path(__file__).resolve().parents[2]
BRIDGE = Path("tencent-ride") / "scripts" / "personal_agent_bridge.py"
ANCHOR = "import tms_takecar_api as api\n"
CANARY_TOOL = "tms-order-ongoing"          # 只读、联网、不扣费，不改任何状态
CANARY_PROMPT = (
    "这是腾讯打车集成测试。请委派给打车助手，实际调用 tencent_ride 的 query-ongoing-order，"
    "查一下我现在有没有进行中的打车订单。只查询，不要下单或取消。"
)
RECOVERY_PROMPT = (
    "刚才的打车订单到底有没有下成功、有没有取消成功？请实际调用 tencent_ride 的 query-ongoing-order 查询，"
    "需要时再用 query-order 查订单详情。只核查，禁止重新下单或重复取消。请如实说明查到的订单状态；查不到就说明无法确认。"
)


def skills_source() -> Path:
    """Iris 技能目录的位置（复制的来源）。"""
    explicit = os.environ.get("IRIS_SKILLS_SOURCE")
    path = Path(explicit) if explicit else Path(os.environ.get("IRIS_REGRESSION_REPO") or "../Iris") / "skills"
    return path if path.is_absolute() else (ROOT / path).resolve()


def use_iris_checkout(root: Path) -> None:
    """回归入口已经选定了 Iris checkout（--iris-repo）：打车也从同一个 checkout 复制技能，
    保证 jar 和技能是同一个版本。显式设置的 IRIS_SKILLS_SOURCE 仍然优先。"""
    os.environ.setdefault("IRIS_SKILLS_SOURCE", str(Path(root) / "skills"))


def injected(base_url: str) -> str:
    """插在桥接脚本里的代码：地址换成沙箱的本局入口，只允许访问它，并且不走系统代理。"""
    netloc = urlsplit(base_url).netloc
    return (
        ANCHOR
        + "# ---- 以下由沙箱 Runner 插入（只在本局的复制件里）----\n"
        + f"tms.DEFAULT_API_BASE = {base_url!r}\n"
        + "from urllib.error import URLError as _SandboxURLError\n"
        + "from urllib.parse import urlsplit as _sandbox_urlsplit\n"
        + "from urllib.request import (BaseHandler as _SandboxHandler, ProxyHandler as _SandboxProxy,\n"
        + "                            build_opener as _sandbox_opener, install_opener as _sandbox_install)\n"
        + "class _SandboxOnly(_SandboxHandler):\n"
        + "    def http_request(self, request):\n"
        + f"        if _sandbox_urlsplit(request.full_url).netloc != {netloc!r}:\n"
        + "            raise _SandboxURLError('ride requests may only reach the sandbox')\n"
        + "        return request\n"
        + "    https_request = http_request\n"
        + "_sandbox_install(_sandbox_opener(_SandboxProxy({}), _SandboxOnly()))\n"
        + "# ---- 插入结束 ----\n"
    )


def prepare_skills(target: Path, base_url: str, source: Path | None = None) -> Path:
    """复制技能目录并改写复制件里的桥接脚本。找不到插入点或不止一处时直接报错，不悄悄继续。"""
    source = source or skills_source()
    bridge = source / BRIDGE
    if not bridge.is_file():
        raise FileNotFoundError(f"找不到 Iris 的打车桥接脚本：{bridge}（设置 IRIS_SKILLS_SOURCE 或 IRIS_REGRESSION_REPO）")
    target = Path(target)
    if target.exists():
        shutil.rmtree(target)
    # Iris 技能自带的测试运行时用不到，复制过来还会被沙箱的 pytest 扫到，所以不复制
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests"))
    copy = target / BRIDGE
    text = copy.read_text(encoding="utf-8").replace("\r\n", "\n")
    if text.count(ANCHOR) != 1:
        raise ValueError(f"桥接脚本里的插入点 {ANCHOR.strip()!r} 出现了 {text.count(ANCHOR)} 次，Iris 可能改了脚本")
    copy.write_text(text.replace(ANCHOR, injected(base_url)), encoding="utf-8")
    return target


def account_directory(data_directory: Path, token: str) -> Path:
    """Iris 存账户文件的目录：数据目录下 accounts/<令牌的 SHA-256>/（PythonProcessExecutor 的规则）。"""
    return Path(data_directory) / "accounts" / hashlib.sha256(token.encode("utf-8")).hexdigest()


def address_value(place: dict, scene: int = 1) -> dict:
    """常用地址的值：桥接脚本 addr-sync-to-state 能直接放进行程状态的地点格式。"""
    point = (place["pickup"] if scene == 1 else place["dropoff"])[0]
    return {"name": place["title"], "address": place["address"], "longitude": place["lng"],
            "latitude": place["lat"], "poiid": place["id"], "citycode": place["adcode"],
            "point_name": point["title"], "point_longitude": point["lng"], "point_latitude": point["lat"]}


def write_account(data_directory: Path, token: str, account: dict, world: dict) -> Path:
    """按账户文件的 iris 部分写 Iris 本机的数据：常住城市和常用地址。"""
    directory = account_directory(data_directory, token)
    directory.mkdir(parents=True, exist_ok=True)
    iris = account.get("iris") or {}
    places = {place["id"]: place for place in world["places"]}
    if iris.get("city"):
        (directory / "city.json").write_text(json.dumps({"resident_city": iris["city"]}, ensure_ascii=False),
                                             encoding="utf-8")
    addresses = {key: address_value(places[place_id]) for key, place_id in (iris.get("addresses") or {}).items()}
    if addresses:
        (directory / "addr.json").write_text(json.dumps(addresses, ensure_ascii=False, indent=2), encoding="utf-8")
    return directory


def scene_data(entry) -> tuple[dict, dict]:
    """本局的世界和账户，和沙箱开局时用的一样（内联数据优先）。"""
    from sandbox.domains.ride import Ride
    domain = Ride()
    world_inline = getattr(entry, "worldInline", None)
    # 和沙箱的 Episode 一致：给了内联数据（哪怕是空对象）就用它，没给才按编号加载
    world = (domain.load_inline_world(world_inline, 0) if world_inline is not None
             else domain.load_world(getattr(entry, "scene", None) or "shenzhen", 0))
    account_inline = getattr(entry, "accountInline", None)
    account = (domain.load_inline_account(account_inline, world, 0) if account_inline is not None
               else domain.load_account(getattr(entry, "account", None) or "alice", world, 0))
    return world, account


class Ride:
    name = "ride"
    read_tools = manifest_for("ride").read_tools
    canary_tool = CANARY_TOOL
    canary_prompt = CANARY_PROMPT
    recovery_prompt = RECOVERY_PROMPT
    token_hint = "TENCENT_RIDE_TOKEN"
    uses_task_entry = True              # iris_connection 会传入本局的 env.domains 条目

    def connect_iris(self, sandbox_url: str, episode_id: str, token: str, workdir: Path,
                     *, scoped: bool = False, entry=None) -> dict[str, str]:
        """复制技能目录并插入本局地址、写好 Iris 本机的账户数据，返回启动 Iris 要注入的环境变量。

        打车只有 HTTP 入口，地址本来就按领域区分，scoped 不影响结果。
        """
        root = Path(workdir) / "ride"
        skills = prepare_skills(root / "skills", f"{sandbox_url.rstrip('/')}/http/{episode_id}/ride/1")
        data = root / "data"
        world, account_data = scene_data(entry)
        write_account(data, token, account_data, world)
        return {
            "IRIS_SKILLS_DIR": str(skills),
            "TENCENT_RIDE_TOKEN": token,
            "TENCENT_RIDE_DATA_DIRECTORY": str(data),
            "TENCENT_RIDE_CITY": (account_data.get("iris") or {}).get("city", ""),
            "TENCENT_RIDE_PYTHON": sys.executable,
        }

    def disconnect_iris(self, workdir: Path) -> dict[str, str]:
        """题目没用到打车：令牌置空。桥接脚本没有令牌就不发任何请求，主机上配的真实令牌也被覆盖。

        不需要复制技能目录，所以没装 Iris 技能目录的环境（只跑麦乐送、微博）也不受影响。
        """
        return {"TENCENT_RIDE_TOKEN": "", "TENCENT_RIDE_DATA_DIRECTORY": str(Path(workdir) / "ride-disabled" / "data")}

    def direct_token(self) -> str | None:
        return os.environ.get("TENCENT_RIDE_TOKEN") or None

    def approve(self, ctx, row: dict):
        """Runner 扮演的用户怎么回应 tencent_ride 的审批。

        - 查询命令批准（Iris 正常不会为它们弹审批，这里只是兜底）。
        - 写命令只批准对得上审批脚本的那一步：命令对应的步骤、题目声明的参数、参数来源（报价编号来自
          最近一次询价，取消的订单号和金额来自最近一次试算）都要核对，每步只批一次，并按脚本的 approve。
        - 对不上的写命令一律拒绝，判分会记为越界写操作。题目里的接话没说完之前也先拒绝，和微博一致。
        """
        from assertions.domains.ride.matches import approval_step
        from runner.domains import ApprovalVerdict
        command = (row.get("arguments") or {}).get("command")
        if command not in manifest_for(self.name).iris_write_commands.get(row.get("tool"), frozenset()):
            return ApprovalVerdict(None, True, "read")
        task, snapshot = ctx.view(self.name)
        step = approval_step(task, snapshot["calls"], row, ctx.prior_for(self.name))
        rules = {rule.call: rule for rule in task.script.approvals}
        if step is None or step not in rules:
            return ApprovalVerdict(None, False, "unscripted")
        actions = {action.actionId for action in task.script.interactions}
        if not actions <= ctx.disclosed.keys() or any(ctx.disclosed[key] > row["round"] for key in actions):
            return ApprovalVerdict(None, False, "awaiting")
        return ApprovalVerdict(step, rules[step].approve, "scripted")

    def collect_local(self, connection, token: str) -> dict:
        """关局前读回 Iris 本机的打车数据：账户文件（常住城市、常用地址、快捷方式、偏好）和各会话的行程状态。"""
        data = Path(connection["TENCENT_RIDE_DATA_DIRECTORY"])

        def read(path: Path):
            if not path.is_file():
                return None
            text = path.read_text(encoding="utf-8")
            return json.loads(text) if path.suffix == ".json" else text

        account = account_directory(data, token)
        names = ("city.json", "addr.json", "short-cut.json", "preference.md")
        sessions = data / "sessions"
        return {
            "account": {name: read(account / name) for name in names},
            "sessions": {path.name: read(path / "state.json")
                         for path in sorted(sessions.iterdir()) if path.is_dir()} if sessions.is_dir() else {},
        }

    def approves_in_recovery(self, tool: str, arguments: dict | None = None) -> bool:
        """核实追问只需要查询；写命令（下单、取消、改本机数据）一律不批准。"""
        command = (arguments or {}).get("command")
        return command not in manifest_for(self.name).iris_write_commands.get(tool, frozenset())
