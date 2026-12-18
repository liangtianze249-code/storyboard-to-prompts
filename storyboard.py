"""离线 JSON 分镜转逐镜绘图提示词工具。

仅依赖 Python 3.10+ 标准库，将结构化 JSON 分镜脚本编译为易于复制的
Markdown 文档与结构化 JSON 文件，输出至指定的新目录以避免覆盖历史结果。
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
from typing import Any

SCHEMA_VERSION = "1.0"
DEFAULT_TITLE = "未命名分镜"
MARKDOWN_FILENAME = "prompts.md"
JSON_FILENAME = "prompts.json"

_TAG_SPLIT_RE = re.compile(r"[,，、;；\r\n]+")
_ASPECT_RATIO_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[:：]\s*(\d+(?:\.\d+)?)\s*$")


class StoryboardError(Exception):
    """分镜转换工具的基础异常类型。"""


class InputFileError(StoryboardError):
    """输入文件读取或 JSON 语法解析失败。"""


class ValidationError(StoryboardError):
    """输入 JSON 结构或字段校验失败。"""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        summary = "分镜配置校验失败，请检查以下问题：\n" + "\n".join(
            f"  - {item}" for item in self.errors
        )
        super().__init__(summary)


class OutputConflictError(StoryboardError):
    """输出目录已存在或无法安全写入。"""


@dataclass(frozen=True, slots=True)
class GlobalConfig:
    """全局视觉与约束设定。"""

    style: list[str]
    aspect_ratio: str
    negative: list[str]
    lighting: str
    palette: str
    mood: str
    quality: list[str]


@dataclass(frozen=True, slots=True)
class CompiledShot:
    """单个镜头的编译结果。"""

    index: int
    shot_id: str
    title: str
    aspect_ratio: str
    subject: str
    composition: str
    scene: str
    style: list[str]
    lighting: str
    palette: str
    mood: str
    details: list[str]
    notes: str
    positive_prompt: str
    negative_prompt: str
    negative_items: list[str]
    copy_block: str


@dataclass(frozen=True, slots=True)
class CompiledStoryboard:
    """整套分镜的编译结果。"""

    title: str
    source_name: str
    global_config: GlobalConfig
    shots: list[CompiledShot]


def _split_tags(text: str) -> list[str]:
    """按常见中英文分隔符拆分标签串并去除空白。"""
    return [part.strip() for part in _TAG_SPLIT_RE.split(text) if part.strip()]


def _dedupe_preserve_order(items: Sequence[str]) -> list[str]:
    """保持原始顺序去除重复项（忽略首尾空白）。"""
    seen: set[str] = set()
    result: list[str] = []
    for raw in items:
        cleaned = raw.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return result


def _parse_optional_str(
    data: dict[str, Any],
    key: str,
    path: str,
    errors: list[str],
    *,
    default: str = "",
) -> str:
    if key not in data or data[key] is None:
        return default
    raw = data[key]
    if not isinstance(raw, str):
        errors.append(f"{path} 必须是字符串。")
        return default
    return raw.strip()


def _parse_required_str(
    data: dict[str, Any],
    key: str,
    path: str,
    errors: list[str],
) -> str:
    if key not in data or data[key] is None:
        errors.append(f"{path} 为必填字段，不能为空。")
        return ""
    raw = data[key]
    if not isinstance(raw, str):
        errors.append(f"{path} 必须是字符串。")
        return ""
    cleaned = raw.strip()
    if not cleaned:
        errors.append(f"{path} 不能为空白字符串。")
        return ""
    return cleaned


def _parse_tag_list(
    data: dict[str, Any],
    key: str,
    path: str,
    errors: list[str],
    *,
    required: bool = False,
) -> list[str]:
    if key not in data or data[key] is None:
        if required:
            errors.append(f"{path} 为必填字段，可填写字符串或字符串列表。")
        return []

    raw = data[key]
    items: list[str] = []
    if isinstance(raw, str):
        items = _split_tags(raw)
    elif isinstance(raw, list):
        for idx, element in enumerate(raw):
            if not isinstance(element, str):
                errors.append(f"{path}[{idx}] 必须是字符串。")
                continue
            items.extend(_split_tags(element))
    else:
        errors.append(f"{path} 必须是字符串或字符串列表。")
        return []

    cleaned = _dedupe_preserve_order(items)
    if required and not cleaned:
        errors.append(f"{path} 不能为空，请至少填写一项有效内容。")
    return cleaned


def _parse_aspect_ratio(
    data: dict[str, Any],
    key: str,
    path: str,
    errors: list[str],
    *,
    required: bool,
) -> str:
    if key not in data or data[key] is None:
        if required:
            errors.append(f'{path} 为必填字段，例如 "16:9" 或 "3:4"。')
        return ""

    raw = data[key]
    if not isinstance(raw, str):
        errors.append(f'{path} 必须是字符串，例如 "16:9"。')
        return ""

    stripped = raw.strip()
    if not stripped:
        if required:
            errors.append(f'{path} 不能为空，请填写如 "16:9" 或 "1:1" 的画幅比例。')
        return ""

    match = _ASPECT_RATIO_RE.match(stripped)
    if not match:
        errors.append(
            f'{path} 格式无效（当前值：{raw!r}），请使用 "宽:高" 格式，例如 "16:9" 或 "2.39:1"。'
        )
        return ""

    width_str, height_str = match.group(1), match.group(2)
    if float(width_str) <= 0 or float(height_str) <= 0:
        errors.append(f"{path} 的宽高数值必须大于 0（当前值：{raw!r}）。")
        return ""

    return f"{width_str}:{height_str}"


def _build_positive_prompt(
    *,
    subject: str,
    composition: str,
    scene: str,
    lighting: str,
    palette: str,
    mood: str,
    style: Sequence[str],
    details: Sequence[str],
) -> str:
    """按主体、构图、场景、光影色调氛围、画风、细节顺序拼接正向提示词。"""
    segments: list[str] = [subject, composition]
    if scene:
        segments.append(scene)
    if lighting:
        segments.append(lighting)
    if palette:
        segments.append(f"色调：{palette}")
    if mood:
        segments.append(f"氛围：{mood}")
    segments.extend(style)
    segments.extend(details)
    return "，".join(_dedupe_preserve_order(segments))


def _build_copy_block(
    *,
    positive_prompt: str,
    negative_prompt: str,
    aspect_ratio: str,
) -> str:
    """生成单镜可直接整段复制的纯文本提示块。"""
    lines = [f"正向提示词：{positive_prompt}"]
    if negative_prompt:
        lines.append(f"负面约束：{negative_prompt}")
    lines.append(f"画幅比例：{aspect_ratio}")
    return "\n".join(lines)


def _fenced_block(content: str, lang: str = "text") -> str:
    """生成不会与正文反引号冲突的 Markdown 代码块。"""
    longest = 0
    for match in re.finditer(r"`+", content):
        length = len(match.group(0))
        if length > longest:
            longest = length
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{content}\n{fence}"


def _escape_table_cell(text: str) -> str:
    """转义 Markdown 表格单元格中的竖线与换行符。"""
    collapsed = " ".join(text.splitlines()).strip()
    return collapsed.replace("|", r"\|")


def load_json_file(input_path: Path) -> Any:
    """读取并解析 UTF-8 编码的 JSON 文件，失败时抛出友好错误。"""
    if not input_path.exists():
        raise InputFileError(f"找不到输入文件：{input_path}")
    if input_path.is_dir():
        raise InputFileError(f"输入路径是目录而非 JSON 文件：{input_path}")

    try:
        text = input_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputFileError(
            f"无法以 UTF-8 编码读取文件 {input_path}，请将文件保存为 UTF-8 编码后重试。"
        ) from exc
    except OSError as exc:
        raise InputFileError(
            f"读取输入文件失败（{input_path}）：{exc.strerror or exc}"
        ) from exc

    if not text.strip():
        raise InputFileError(f"输入文件为空：{input_path}")

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputFileError(
            f"JSON 语法错误（第 {exc.lineno} 行，第 {exc.colno} 列）：{exc.msg}"
        ) from exc


def compile_storyboard(
    raw_data: Any,
    *,
    source_name: str = "",
) -> CompiledStoryboard:
    """校验原始 JSON 数据并编译为逐镜绘图提示词对象。"""
    if not isinstance(raw_data, dict):
        raise ValidationError(["JSON 顶层结构必须是对象（例如 {\"global\": {...}, \"shots\": [...]}）。"])

    errors: list[str] = []

    raw_title = _parse_optional_str(raw_data, "title", "title", errors, default="")
    title = raw_title or DEFAULT_TITLE

    raw_global = raw_data.get("global")
    if not isinstance(raw_global, dict):
        errors.append("global 为必填对象，用于声明全局画风、画幅与负面约束。")
        global_config = GlobalConfig(
            style=[],
            aspect_ratio="",
            negative=[],
            lighting="",
            palette="",
            mood="",
            quality=[],
        )
    else:
        global_config = GlobalConfig(
            style=_parse_tag_list(raw_global, "style", "global.style", errors, required=True),
            aspect_ratio=_parse_aspect_ratio(
                raw_global, "aspect_ratio", "global.aspect_ratio", errors, required=True
            ),
            negative=_parse_tag_list(raw_global, "negative", "global.negative", errors),
            lighting=_parse_optional_str(raw_global, "lighting", "global.lighting", errors),
            palette=_parse_optional_str(raw_global, "palette", "global.palette", errors),
            mood=_parse_optional_str(raw_global, "mood", "global.mood", errors),
            quality=_parse_tag_list(raw_global, "quality", "global.quality", errors),
        )

    raw_shots = raw_data.get("shots")
    compiled_shots: list[CompiledShot] = []
    if not isinstance(raw_shots, list) or len(raw_shots) == 0:
        errors.append("shots 必须是非空列表，请至少定义一个镜头。")
    else:
        seen_ids: set[str] = set()
        for idx, item in enumerate(raw_shots):
            shot_path = f"shots[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"{shot_path} 必须是对象。")
                continue

            default_id = f"S{idx + 1:02d}"
            raw_id = _parse_optional_str(item, "id", f"{shot_path}.id", errors, default="")
            shot_id = raw_id or default_id
            if shot_id in seen_ids:
                errors.append(f"{shot_path}.id 镜号重复：{shot_id!r}，请保证每个镜头编号唯一。")
            else:
                seen_ids.add(shot_id)

            shot_title = (
                _parse_optional_str(item, "title", f"{shot_path}.title", errors, default="")
                or f"第 {idx + 1} 镜"
            )
            subject = _parse_required_str(item, "subject", f"{shot_path}.subject", errors)
            composition = _parse_required_str(
                item, "composition", f"{shot_path}.composition", errors
            )
            scene = _parse_optional_str(item, "scene", f"{shot_path}.scene", errors)
            shot_style = _parse_tag_list(item, "style", f"{shot_path}.style", errors)
            shot_ratio = _parse_aspect_ratio(
                item, "aspect_ratio", f"{shot_path}.aspect_ratio", errors, required=False
            )
            shot_negative = _parse_tag_list(item, "negative", f"{shot_path}.negative", errors)
            shot_lighting = _parse_optional_str(item, "lighting", f"{shot_path}.lighting", errors)
            shot_palette = _parse_optional_str(item, "palette", f"{shot_path}.palette", errors)
            shot_mood = _parse_optional_str(item, "mood", f"{shot_path}.mood", errors)
            shot_details = _parse_tag_list(item, "details", f"{shot_path}.details", errors)
            notes = _parse_optional_str(item, "notes", f"{shot_path}.notes", errors)

            merged_style = _dedupe_preserve_order([*global_config.style, *shot_style])
            merged_ratio = shot_ratio or global_config.aspect_ratio
            merged_negative = _dedupe_preserve_order([*global_config.negative, *shot_negative])
            merged_lighting = shot_lighting or global_config.lighting
            merged_palette = shot_palette or global_config.palette
            merged_mood = shot_mood or global_config.mood
            merged_details = _dedupe_preserve_order([*shot_details, *global_config.quality])

            positive_prompt = _build_positive_prompt(
                subject=subject,
                composition=composition,
                scene=scene,
                lighting=merged_lighting,
                palette=merged_palette,
                mood=merged_mood,
                style=merged_style,
                details=merged_details,
            )
            negative_prompt = "，".join(merged_negative)
            copy_block = _build_copy_block(
                positive_prompt=positive_prompt,
                negative_prompt=negative_prompt,
                aspect_ratio=merged_ratio,
            )

            compiled_shots.append(
                CompiledShot(
                    index=idx + 1,
                    shot_id=shot_id,
                    title=shot_title,
                    aspect_ratio=merged_ratio,
                    subject=subject,
                    composition=composition,
                    scene=scene,
                    style=merged_style,
                    lighting=merged_lighting,
                    palette=merged_palette,
                    mood=merged_mood,
                    details=merged_details,
                    notes=notes,
                    positive_prompt=positive_prompt,
                    negative_prompt=negative_prompt,
                    negative_items=merged_negative,
                    copy_block=copy_block,
                )
            )

    if errors:
        raise ValidationError(errors)

    return CompiledStoryboard(
        title=title,
        source_name=source_name,
        global_config=global_config,
        shots=compiled_shots,
    )


def render_json_dict(storyboard: CompiledStoryboard) -> dict[str, Any]:
    """将编译结果转换为可序列化的字典结构。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "title": storyboard.title,
        "source_file": storyboard.source_name,
        "shot_count": len(storyboard.shots),
        "global": {
            "style": storyboard.global_config.style,
            "aspect_ratio": storyboard.global_config.aspect_ratio,
            "negative": storyboard.global_config.negative,
            "lighting": storyboard.global_config.lighting,
            "palette": storyboard.global_config.palette,
            "mood": storyboard.global_config.mood,
            "quality": storyboard.global_config.quality,
        },
        "shots": [
            {
                "index": shot.index,
                "id": shot.shot_id,
                "title": shot.title,
                "aspect_ratio": shot.aspect_ratio,
                "subject": shot.subject,
                "composition": shot.composition,
                "scene": shot.scene,
                "style": shot.style,
                "lighting": shot.lighting,
                "palette": shot.palette,
                "mood": shot.mood,
                "details": shot.details,
                "notes": shot.notes,
                "positive_prompt": shot.positive_prompt,
                "negative_prompt": shot.negative_prompt,
                "negative_items": shot.negative_items,
                "copy_block": shot.copy_block,
            }
            for shot in storyboard.shots
        ],
    }


def render_json(storyboard: CompiledStoryboard) -> str:
    """将编译结果渲染为格式化的 UTF-8 JSON 文本。"""
    return json.dumps(render_json_dict(storyboard), ensure_ascii=False, indent=2) + "\n"


def render_markdown(storyboard: CompiledStoryboard) -> str:
    """将编译结果渲染为易读、易复制的 Markdown 文档。"""
    g = storyboard.global_config
    lines: list[str] = [
        f"# {storyboard.title}",
        "",
        "## 全局设定",
        "",
        f"- **镜头总数**：{len(storyboard.shots)}",
        f"- **默认画幅**：`{g.aspect_ratio}`",
        f"- **全局画风**：{'，'.join(g.style)}",
    ]

    if g.lighting:
        lines.append(f"- **默认光线**：{g.lighting}")
    if g.palette:
        lines.append(f"- **默认色调**：{g.palette}")
    if g.mood:
        lines.append(f"- **默认氛围**：{g.mood}")
    if g.quality:
        lines.append(f"- **全局画质标签**：{'，'.join(g.quality)}")
    if g.negative:
        lines.append(f"- **全局负面约束**：{'，'.join(g.negative)}")
    if storyboard.source_name:
        lines.append(f"- **源文件**：`{storyboard.source_name}`")

    lines.extend(
        [
            "",
            "## 分镜总览",
            "",
            "| 镜号 | 标题 | 画幅 | 主体摘要 | 构图摘要 |",
            "| --- | --- | --- | --- | --- |",
        ]
    )

    for shot in storyboard.shots:
        lines.append(
            f"| {_escape_table_cell(shot.shot_id)} "
            f"| {_escape_table_cell(shot.title)} "
            f"| `{_escape_table_cell(shot.aspect_ratio)}` "
            f"| {_escape_table_cell(shot.subject)} "
            f"| {_escape_table_cell(shot.composition)} |"
        )

    lines.extend(["", "## 逐镜提示词", ""])

    for shot in storyboard.shots:
        lines.extend(
            [
                f"### {shot.shot_id} · {shot.title}",
                "",
                f"- **画幅**：`{shot.aspect_ratio}`",
                f"- **主体**：{shot.subject}",
                f"- **构图**：{shot.composition}",
            ]
        )
        if shot.scene:
            lines.append(f"- **场景**：{shot.scene}")
        if shot.notes:
            lines.append(f"- **备注**：{shot.notes}")

        lines.extend(
            [
                "",
                "**正向提示词（可直接复制）**",
                "",
                _fenced_block(shot.positive_prompt, "text"),
                "",
            ]
        )

        if shot.negative_prompt:
            lines.extend(
                [
                    "**负面约束（可直接复制）**",
                    "",
                    _fenced_block(shot.negative_prompt, "text"),
                    "",
                ]
            )

        lines.extend(
            [
                "**整段复制块**",
                "",
                _fenced_block(shot.copy_block, "text"),
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def write_outputs(
    storyboard: CompiledStoryboard,
    output_dir: Path,
) -> tuple[Path, Path]:
    """将 Markdown 与 JSON 输出到指定的新目录，拒绝覆盖已有目录或文件。"""
    if not str(output_dir).strip():
        raise OutputConflictError("输出目录路径不能为空，请指定一个新的目录路径。")

    if output_dir.exists():
        if output_dir.is_dir():
            raise OutputConflictError(
                f"输出目录已存在：{output_dir}。为避免覆盖已有内容，请指定一个新的目录路径。"
            )
        raise OutputConflictError(
            f"输出路径已存在且不是目录：{output_dir}。为避免覆盖已有文件，请指定一个新的目录路径。"
        )

    markdown_text = render_markdown(storyboard)
    json_text = render_json(storyboard)

    try:
        output_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise OutputConflictError(
            f"输出目录已存在：{output_dir}。为避免覆盖已有内容，请指定一个新的目录路径。"
        ) from exc
    except OSError as exc:
        raise OutputConflictError(
            f"无法创建输出目录（{output_dir}）：{exc.strerror or exc}"
        ) from exc

    md_path = output_dir / MARKDOWN_FILENAME
    json_path = output_dir / JSON_FILENAME

    try:
        with md_path.open("x", encoding="utf-8", newline="\n") as md_file:
            md_file.write(markdown_text)
        with json_path.open("x", encoding="utf-8", newline="\n") as json_file:
            json_file.write(json_text)
    except FileExistsError as exc:
        raise OutputConflictError(
            f"目标文件已存在，已中止写入以避免覆盖：{exc.filename or output_dir}"
        ) from exc
    except OSError as exc:
        raise OutputConflictError(
            f"写入输出文件失败：{exc.strerror or exc}"
        ) from exc

    return md_path, json_path


def convert_file(
    input_path: Path,
    output_dir: Path,
) -> tuple[CompiledStoryboard, Path, Path]:
    """从输入 JSON 文件完成读取、校验、编译并输出到新目录。"""
    raw_data = load_json_file(input_path)
    storyboard = compile_storyboard(raw_data, source_name=input_path.name)
    md_path, json_path = write_outputs(storyboard, output_dir)
    return storyboard, md_path, json_path


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="storyboard.py",
        description="离线将 JSON 分镜脚本转换为逐镜绘图提示词，输出易复制的 Markdown 与 JSON 到新目录。",
        epilog="示例：python storyboard.py example.json -o output_prompts",
    )
    parser.add_argument(
        "input_file",
        type=Path,
        help="输入的分镜 JSON 文件路径。",
    )
    parser.add_argument(
        "-o",
        "--output",
        dest="output_dir",
        type=Path,
        required=True,
        help="输出目录路径（必须是不存在的新目录，防止覆盖已有文件）。",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口函数，返回进程退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        storyboard, md_path, json_path = convert_file(args.input_file, args.output_dir)
    except OutputConflictError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except StoryboardError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(f"转换完成：《{storyboard.title}》，共生成 {len(storyboard.shots)} 个镜头。")
    print(f"Markdown 输出：{md_path}")
    print(f"JSON 输出：{json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
