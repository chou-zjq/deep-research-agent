"""Docker 构建前自检（本机没有 Docker 时的替代验证）。

检查 Dockerfile 里引用的路径、依赖、命令是否与仓库真实情况一致，
避免「写了个看起来对但根本跑不起来」的 Dockerfile。

运行：python scripts/check_docker.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = ROOT / "Dockerfile"

ok = True


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  ({detail})" if detail else ""))
    if not cond:
        ok = False


def main() -> int:
    if not DOCKERFILE.exists():
        print("❌ 找不到 Dockerfile")
        return 1

    text = DOCKERFILE.read_text(encoding="utf-8")

    print("=" * 60)
    print("1) 基础结构")
    print("=" * 60)
    check("有 syntax 指令", text.lstrip().startswith("# syntax=docker/dockerfile"))
    stages = re.findall(r"^FROM\s+\S+\s+AS\s+(\w+)", text, re.M | re.I)
    check("多阶段构建（>=2 个 stage）", len(stages) >= 2, f"stages={stages}")
    check("builder 阶段存在", "builder" in [s.lower() for s in stages])
    check("runtime 阶段存在", "runtime" in [s.lower() for s in stages])
    check("从 builder 拷贝 venv", "COPY --from=builder /opt/venv" in text)

    print("\n" + "=" * 60)
    print("2) 安全与运行身份")
    print("=" * 60)
    check("创建非 root 用户", "useradd" in text)
    check("切换为非 root", re.search(r"^USER\s+(?!root)", text, re.M) is not None)
    check("没有 USER root", "USER root" not in text)
    check("有 HEALTHCHECK", "HEALTHCHECK" in text)
    check("暴露 8000 端口", "EXPOSE 8000" in text)

    print("\n" + "=" * 60)
    print("3) 数据持久化")
    print("=" * 60)
    check("声明 VOLUME", "VOLUME" in text)
    check("/data 目录已创建", "mkdir -p /data" in text)
    check("DATABASE_URL 指向 /data", "sqlite:////data/app.db" in text)
    check("chown 了 /data", "chown" in text and "/data" in text)

    print("\n" + "=" * 60)
    print("4) COPY 路径在仓库中真实存在")
    print("=" * 60)
    for m in re.finditer(r"^COPY\s+(?:--chown=\S+\s+)?(\S+)\s+", text, re.M):
        src = m.group(1)
        if src.startswith("--from"):
            continue
        local = ROOT / src.rstrip("/")
        check(f"源路径存在: {src}", local.exists())

    print("\n" + "=" * 60)
    print("5) 依赖与 pyproject 对齐")
    print("=" * 60)
    pyproject = (ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    # 抽取 pyproject 里的包名（去掉版本约束）
    declared = set()
    for line in pyproject.splitlines():
        m = re.match(r'\s*"([A-Za-z0-9_\-\[\]]+)', line)
        if m and "==" not in line and ">=" in line:
            pkg = m.group(1).split("[")[0].lower()
            declared.add(pkg)

    # Dockerfile 里 pip install 的包
    install_match = re.search(r"pip install\s+((?:[^\n]*\\\n)*[^\n]*)", text)
    installed = set()
    if install_match:
        raw = install_match.group(1).replace("\\\n", " ")
        for tok in raw.split():
            tok = tok.strip('"').strip("'")
            if tok.startswith("-"):
                continue
            pkg = tok.split("[")[0].split(">=")[0].split("==")[0].lower()
            if pkg:
                installed.add(pkg)

    missing = {d for d in declared if d not in installed and d not in {"pytest", "pytest-asyncio"}}
    check(
        "pyproject 的运行时依赖都已安装",
        not missing,
        f"缺: {sorted(missing)}" if missing else f"共 {len(installed)} 个",
    )

    print("\n" + "=" * 60)
    print("6) 启动命令")
    print("=" * 60)
    check("CMD 用 uvicorn", "uvicorn" in text)
    check("指向 app.main:app", "app.main:app" in text)
    check("PYTHONPATH 包含 /app/backend", "/app/backend" in text)
    check(
        "backend/app/main.py 存在",
        (ROOT / "backend" / "app" / "main.py").exists(),
    )

    print("\n" + "=" * 60)
    print("7) .dockerignore 覆盖关键排除项")
    print("=" * 60)
    di = ROOT / ".dockerignore"
    check(".dockerignore 存在", di.exists())
    if di.exists():
        dtext = di.read_text(encoding="utf-8")
        for pat in (".venv", "node_modules", ".env", "*.db"):
            check(f"排除 {pat}", pat in dtext)

    print("\n" + "=" * 60)
    print("✅ Dockerfile 静态检查通过" if ok else "❌ Dockerfile 有问题")
    print("=" * 60)
    print(
        "\n注意：本机未安装 Docker，以上是静态检查。"
        "真实构建需在装有 Docker Desktop 的机器上执行 docker build。"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
