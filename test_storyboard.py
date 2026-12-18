"""storyboard.py 的单元测试（仅使用 Python 标准库 unittest）。"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import storyboard


class StoryboardCompilerTest(unittest.TestCase):
    """覆盖核心编译、渲染、防覆盖与错误处理的单元测试。"""

    def test_example_json_end_to_end(self) -> None:
        """验证自带中文虚构样例能完整编译并输出 Markdown 与 JSON。"""
        example_path = Path(__file__).resolve().parent / "example.json"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "example_out"
            compiled, md_path, json_path = storyboard.convert_file(example_path, out_dir)

            self.assertEqual(compiled.title, "青瓦雨巷的折纸灯")
            self.assertEqual(len(compiled.shots), 4)
            self.assertTrue(md_path.is_file())
            self.assertTrue(json_path.is_file())

            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("# 青瓦雨巷的折纸灯", md_text)
            self.assertIn("### S01 · 雨巷初亮", md_text)
            self.assertIn("### S04 · 灯影远行", md_text)
            self.assertIn("画幅比例：16:9", md_text)

            data = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], storyboard.SCHEMA_VERSION)
            self.assertEqual(data["source_file"], "example.json")
            self.assertEqual(data["shot_count"], 4)
            self.assertEqual(data["shots"][0]["id"], "S01")
            self.assertIn("现代汽车", data["shots"][0]["negative_items"])
            self.assertIn("低清晰度", data["shots"][0]["negative_items"])

    def test_minimal_valid_storyboard_defaults(self) -> None:
        """仅填写最少必填字段时，自动生成默认标题与顺序镜号。"""
        raw = {
            "global": {
                "style": "版画插画，手工质感",
                "aspect_ratio": "3：4",
            },
            "shots": [
                {
                    "subject": "山间木屋升起炊烟",
                    "composition": "远景平视，留白构图",
                }
            ],
        }
        compiled = storyboard.compile_storyboard(raw, source_name="minimal.json")
        self.assertEqual(compiled.title, storyboard.DEFAULT_TITLE)
        self.assertEqual(compiled.global_config.aspect_ratio, "3:4")
        self.assertEqual(len(compiled.shots), 1)

        shot = compiled.shots[0]
        self.assertEqual(shot.shot_id, "S01")
        self.assertEqual(shot.title, "第 1 镜")
        self.assertEqual(shot.aspect_ratio, "3:4")
        self.assertEqual(shot.negative_prompt, "")
        self.assertIn("山间木屋升起炊烟", shot.positive_prompt)
        self.assertIn("版画插画", shot.positive_prompt)
        self.assertNotIn("负面约束：", shot.copy_block)

    def test_global_and_shot_merge_override_and_dedupe(self) -> None:
        """验证全局与单镜的去重合并以及单镜覆盖规则。"""
        raw = {
            "title": "雪原观测站",
            "global": {
                "style": ["冷峻写实", "胶片颗粒"],
                "aspect_ratio": "16:9",
                "lighting": "漫射阴天光",
                "palette": "银白、冷灰",
                "mood": "克制静谧",
                "quality": ["细节锐利"],
                "negative": ["模糊", "水印"],
            },
            "shots": [
                {
                    "id": "A1",
                    "title": "望远镜穹顶",
                    "subject": "观测员在暴风雪前检查金属穹顶",
                    "composition": "低机位仰拍，对称构图",
                    "style": "胶片颗粒、广角纪实",
                    "aspect_ratio": "2.39:1",
                    "lighting": "探照灯强逆光",
                    "palette": "深蓝、琥珀橙",
                    "mood": "紧张压迫",
                    "details": ["雪粒飞舞", "细节锐利"],
                    "negative": "水印，畸形人物",
                    "notes": "不进入正向提示词的导演备注",
                }
            ],
        }
        compiled = storyboard.compile_storyboard(raw)
        shot = compiled.shots[0]

        self.assertEqual(shot.aspect_ratio, "2.39:1")
        self.assertEqual(shot.style, ["冷峻写实", "胶片颗粒", "广角纪实"])
        self.assertEqual(shot.negative_items, ["模糊", "水印", "畸形人物"])
        self.assertEqual(shot.details, ["雪粒飞舞", "细节锐利"])
        self.assertEqual(shot.lighting, "探照灯强逆光")
        self.assertEqual(shot.palette, "深蓝、琥珀橙")
        self.assertEqual(shot.mood, "紧张压迫")
        self.assertNotIn("导演备注", shot.positive_prompt)
        self.assertEqual(shot.positive_prompt.count("胶片颗粒"), 1)
        self.assertEqual(shot.positive_prompt.count("细节锐利"), 1)

    def test_markdown_fence_and_table_escaping(self) -> None:
        """验证正文含反引号或竖线时，Markdown 渲染保持结构完整。"""
        raw = {
            "title": "特殊符号测试",
            "global": {
                "style": "极简线稿",
                "aspect_ratio": "1:1",
            },
            "shots": [
                {
                    "id": "S|1",
                    "title": "含竖线|标题",
                    "subject": "桌上放着刻有 ```标记``` 的木盒",
                    "composition": "俯拍 | 居中构图",
                }
            ],
        }
        compiled = storyboard.compile_storyboard(raw)
        md_text = storyboard.render_markdown(compiled)

        self.assertIn(r"S\|1", md_text)
        self.assertIn(r"含竖线\|标题", md_text)
        self.assertIn("````text", md_text)

    def test_refuse_overwrite_existing_directory_or_file(self) -> None:
        """目标目录已存在（空目录、非空目录或已有文件）时必须拒绝覆盖。"""
        raw = {
            "global": {"style": "素描手绘", "aspect_ratio": "4:3"},
            "shots": [{"subject": "古树与石阶", "composition": "中景三分法"}],
        }
        compiled = storyboard.compile_storyboard(raw)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            empty_dir = base / "existing_empty"
            empty_dir.mkdir()
            with self.assertRaises(storyboard.OutputConflictError):
                storyboard.write_outputs(compiled, empty_dir)
            self.assertEqual(list(empty_dir.iterdir()), [])

            non_empty_dir = base / "existing_non_empty"
            non_empty_dir.mkdir()
            sentinel = non_empty_dir / "prompts.md"
            sentinel.write_text("保留原始内容", encoding="utf-8")
            with self.assertRaises(storyboard.OutputConflictError):
                storyboard.write_outputs(compiled, non_empty_dir)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "保留原始内容")

            existing_file = base / "already_a_file"
            existing_file.write_text("普通文件", encoding="utf-8")
            with self.assertRaises(storyboard.OutputConflictError):
                storyboard.write_outputs(compiled, existing_file)
            self.assertEqual(existing_file.read_text(encoding="utf-8"), "普通文件")

    def test_input_file_errors(self) -> None:
        """验证文件不存在、路径为目录与 JSON 语法错误的友好提示。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            with self.assertRaises(storyboard.InputFileError) as missing_ctx:
                storyboard.load_json_file(base / "missing.json")
            self.assertIn("找不到输入文件", str(missing_ctx.exception))

            with self.assertRaises(storyboard.InputFileError) as dir_ctx:
                storyboard.load_json_file(base)
            self.assertIn("目录", str(dir_ctx.exception))

            broken_json = base / "broken.json"
            broken_json.write_text('{"global": {', encoding="utf-8")
            with self.assertRaises(storyboard.InputFileError) as syntax_ctx:
                storyboard.load_json_file(broken_json)
            self.assertIn("JSON 语法错误", str(syntax_ctx.exception))

            empty_file = base / "empty.json"
            empty_file.write_text("   \n", encoding="utf-8")
            with self.assertRaises(storyboard.InputFileError) as empty_ctx:
                storyboard.load_json_file(empty_file)
            self.assertIn("为空", str(empty_ctx.exception))

    def test_validation_errors_are_collected(self) -> None:
        """验证字段缺失、非法画幅、错误类型与重复镜号会被清晰汇总。"""
        bad_data = {
            "title": 123,
            "global": {
                "style": "",
                "aspect_ratio": "0:9",
                "negative": 42,
            },
            "shots": [
                {
                    "id": "S01",
                    "subject": "海边灯塔",
                    "composition": "",
                    "aspect_ratio": "16x9",
                },
                {
                    "id": "S01",
                    "subject": "",
                    "composition": "广角俯拍",
                },
            ],
        }
        with self.assertRaises(storyboard.ValidationError) as ctx:
            storyboard.compile_storyboard(bad_data)

        joined = "\n".join(ctx.exception.errors)
        self.assertIn("title", joined)
        self.assertIn("global.style", joined)
        self.assertIn("global.aspect_ratio", joined)
        self.assertIn("global.negative", joined)
        self.assertIn("shots[0].composition", joined)
        self.assertIn("shots[0].aspect_ratio", joined)
        self.assertIn("shots[1].id", joined)
        self.assertIn("shots[1].subject", joined)

    def test_cli_exit_codes_and_messages(self) -> None:
        """验证命令行正常执行、输入错误与输出冲突的退出码和中文输出。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            valid_json = base / "ok.json"
            valid_json.write_text(
                json.dumps(
                    {
                        "title": "竹林茶室",
                        "global": {"style": "淡彩手绘", "aspect_ratio": "16:9"},
                        "shots": [
                            {
                                "subject": "窗前茶壶冒出白气",
                                "composition": "近景斜拍，黄金分割构图",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            out_dir = base / "result_v1"
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with (
                contextlib.redirect_stdout(stdout_buf),
                contextlib.redirect_stderr(stderr_buf),
            ):
                code = storyboard.main([str(valid_json), "-o", str(out_dir)])

            self.assertEqual(code, 0)
            self.assertIn("转换完成：《竹林茶室》", stdout_buf.getvalue())
            self.assertEqual(stderr_buf.getvalue(), "")

            # 再次输出到同一目录应返回退出码 2
            stderr_conflict = io.StringIO()
            with contextlib.redirect_stderr(stderr_conflict):
                conflict_code = storyboard.main([str(valid_json), "-o", str(out_dir)])
            self.assertEqual(conflict_code, 2)
            self.assertIn("避免覆盖", stderr_conflict.getvalue())

            # 不存在的输入文件应返回退出码 1
            stderr_missing = io.StringIO()
            with contextlib.redirect_stderr(stderr_missing):
                missing_code = storyboard.main(
                    [str(base / "not_found.json"), "-o", str(base / "result_v2")]
                )
            self.assertEqual(missing_code, 1)
            self.assertIn("找不到输入文件", stderr_missing.getvalue())


if __name__ == "__main__":
    unittest.main()
