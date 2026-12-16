"""Local-only helpers for a WPS resume skill. No network operations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "references" / "bullet-bank.yaml"
MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def wps(name):
    path = Path(name).expanduser().resolve(strict=True)
    require(path.is_file() and path.suffix.lower() == ".wps", "请选择 .wps 原稿")
    with path.open("rb") as f:
        require(f.read(8) == MAGIC, "文件格式不受脚本支持，请在 WPS 中手动确认")
    return path


def clone(source, label):
    path = wps(source)
    before = sha(path.read_bytes())
    require(label.strip() and not any(c in label for c in '/\\:*?"<>|\r\n'), "文件标签无效")
    for number in range(1, 1001):
        tail = "" if number == 1 else f"_v{number}"
        copy = path.with_name(f"{path.stem}_{label}_蓝字副本{tail}.wps")
        try:
            dest = copy.open("xb")
        except FileExistsError:
            continue
        with dest, path.open("rb") as src:
            if hasattr(os, "fchmod"):
                os.fchmod(dest.fileno(), 0o600)
            shutil.copyfileobj(src, dest)
        require(sha(copy.read_bytes()) == before == sha(path.read_bytes()),
                "源文件发生变化或复制不完整，请不要编辑该副本")
        print(json.dumps({"copy": str(copy), "sha256": before}, ensure_ascii=False))
        return
    raise ValueError("同名文件过多，请更换标签")


def check(source, target, digest):
    a, b = wps(source), wps(target)
    require(a.parent == b.parent and not a.samefile(b), "必须是同目录的独立副本")
    require(sha(a.read_bytes()) == digest, "原件发生变化，请核查")
    require(sha(b.read_bytes()) != digest, "副本仍与原件相同")
    print("原件哈希未变，副本内容不同。请在 WPS 中检查实际排版。")


def private_path(path):
    path = Path(path).expanduser().resolve()
    require(path != ROOT and ROOT not in path.parents, "个人数据必须放在技能目录外")
    require(not any((p / ".git").exists() for p in (path, *path.parents)),
            "请使用 Git 仓库外的私有目录")
    return path


def bank_path():
    directory = os.getenv("MVP_RESUME_HOME") or Path.home() / ".mvp-resume-tool"
    return private_path(directory) / "bullet-bank.yaml"


def validate(raw):
    try:
        import yaml
    except ImportError:
        raise ValueError("请先安装 PyYAML") from None

    class UniqueKeys(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            values = super().construct_mapping(node, deep)
            require(len(values) == len(node.value), "YAML 包含重复键")
            return values

    try:
        doc = yaml.load(raw, Loader=UniqueKeys)
    except (yaml.YAMLError, TypeError):
        raise ValueError("YAML 解析失败，请检查格式") from None
    require(isinstance(doc, dict), "缺少顶层映射")
    for name, kind in (("来源", dict), ("基本资料", dict), ("条目", list),
                       ("摘要与技能素材", dict), ("待归属素材", list)):
        require(isinstance(doc.get(name), kind), f"字段缺失或类型错误：{name}")
    employers = doc["基本资料"].get("经历")
    require(isinstance(employers, dict), "基本资料中缺少经历映射")
    rows, topics = {}, set()
    for row in doc["条目"]:
        require(isinstance(row, dict), "经历应为映射")
        for key in ("id", "归属", "主题", "动作"):
            value = row.get(key)
            require(isinstance(value, str) and value.strip() == value and value,
                    f"字符串为空或无效：{key}")
        for key in ("来源", "标签"):
            values = row.get(key)
            require(isinstance(values, list) and values and
                    all(isinstance(x, str) and x.strip() for x in values),
                    f"应为非空字符串列表：{key}")
        require(row["归属"] in employers, "经历归属未登记")
        require(set(row["来源"]) <= doc["来源"].keys(), "条目来源未登记")
        require(row["id"] not in rows, "条目 ID 重复")
        topic = (row["归属"], row["主题"])
        require(topic not in topics, "同一归属下主题重复，请先合并")
        topics.add(topic)
        rows[row["id"]] = row
    return doc, rows


def read_bank(path):
    require(not path.is_symlink(), "请勿使用符号链接作为个人库")
    return path.read_bytes() if path.exists() else TEMPLATE.read_bytes()


def bank():
    raw = read_bank(bank_path())
    _, rows = validate(raw)
    print("SHA256", sha(raw), "条目", len(rows))
    print(raw.decode("utf-8"), end="")


def update(candidate, digest):
    path = bank_path()
    raw = private_path(candidate).read_bytes()
    new_doc, new = validate(raw)
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = folder / ".update.lock"
    try:
        guard = lock.open("xb")
    except FileExistsError:
        raise ValueError("素材库正在更新，请稍后再试") from None
    try:
        previous = read_bank(path)
        require(sha(previous) == digest, "素材库版本已变化，请重读后合并")
        old_doc, old = validate(previous)
        require(old.keys() <= new.keys(), "请保留已有 ID")
        for key, row in old.items():
            require(row["归属"] == new[key]["归属"], "已有条目归属不能改变")
            require(set(row["来源"]) <= set(new[key]["来源"]), "请保留条目来源")
        require(old_doc["来源"].keys() <= new_doc["来源"].keys(), "请保留已登记来源")
        if old_doc == new_doc:
            print("无新增")
            return
        if path.exists():
            history = folder / ".history"
            require(not history.is_symlink(), "备份目录不能为符号链接")
            history.mkdir(mode=0o700, exist_ok=True)
            backup = history / (digest + ".bak")
            if not backup.exists():
                with backup.open("xb") as out:
                    if hasattr(os, "fchmod"):
                        os.fchmod(out.fileno(), 0o600)
                    out.write(previous)
            require(not backup.is_symlink() and sha(backup.read_bytes()) == digest,
                    "备份校验失败")
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
            staged = Path(f.name)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        try:
            require(read_bank(path) == previous, "并发变更，请重新合并")
            os.replace(staged, path)
        finally:
            if staged.exists():
                staged.unlink()
        require(path.read_bytes() == raw, "写入结果未通过复核")
        print("新增", len(new.keys() - old.keys()), "更新",
              sum(new[k] != old[k] for k in old), "总条目", len(new))
    finally:
        guard.close()
        lock.unlink()


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    for name, fields in (("clone", "source label"), ("check", "source target digest"),
                         ("bank", ""), ("update", "candidate digest")):
        cmd = commands.add_parser(name)
        for field in fields.split():
            cmd.add_argument(field)
    args = vars(parser.parse_args())
    action = args.pop("action")
    try:
        {"clone": clone, "check": check, "bank": bank, "update": update}[action](**args)
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
