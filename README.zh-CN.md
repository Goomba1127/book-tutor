# Book Tutor · 英文教材伴读

[English](README.md) · [命令参考](references/commands.md) · [更新记录](CHANGELOG.md)

在自己的 PDF 阅读器中读英文教材，遇到长句、定义或证明再向 AI 提问。下次打开 Codex 或 DeepSeek Harness（DSH），可以从同一个断点继续。也可以单独使用 Python 命令行工具。

> “我自己看 PDF。先讲讲这里的 provided that 是什么意思，证明让我自己试一下。”

**伴读模式**只在需要时提取相关片段。想看完整推导时，可切换到**深入讲解模式**。术语优先保留英文，中文辅助程度可调。系统分别记录最近展示的内容和你确认保存的学习位置。

## 快速开始

建议使用 macOS 或 Linux，Python 3.12。在仓库根目录运行以下命令。PDF 保留在原路径。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
bt() { .venv/bin/python scripts/book_tutor.py "$@"; }
bt doctor
```

替换示例路径，使用尚未注册的教材 ID。以下示例会将第 5 页开头保存为示例教材的断点。

```bash
bt register --book-id demo --pdf "/path/to/textbook.pdf"
bt page --book demo --pdf-page 5 --max-chars 600 --no-mark-shown
bt checkpoint --book demo --location-type page --pdf-page 5 --offset 0
bt resume --book demo
bt continue --book demo --max-chars 600 --no-mark-shown
```

PDF 页码从 1 开始，偏移从当前页或小节清理后文本的第 0 个字符开始。有书签时运行 `bt index --book demo`。印刷目录位于 PDF 第 4 至 7 页时，可运行 `bt index --book demo --toc-pages 4-7`。请按实际情况调整范围并核对结果。没有索引也能按页阅读。

## 接入 Codex 和 DSH

在已创建虚拟环境的仓库根目录运行以下命令，两个平台将共用同一份可信源码。已有安装会自动跳过。

```bash
for root in "$HOME/.codex/skills" "$HOME/.dsh/skills"; do
  mkdir -p "$root"
  target="$root/book-tutor"
  if [ ! -e "$target" ] && [ ! -L "$target" ]; then
    ln -s "$PWD" "$target"
  fi
done
```

新开会话后说“用 book-tutor 进入伴读模式，继续学习 demo”。如果平台无法识别软链接，可以安装独立副本，并把 `BOOKTUTOR_PY` 指向虚拟环境中 Python 的绝对路径。软链接会直接使用更新后的代码，更新前请先审阅变更。

## 隐私与断点恢复

- 两个平台默认共享 `~/Documents/BookTutor`。要更换目录，请在两个环境设置相同的 `BOOKTUTOR_HOME`。单次调用可在子命令前指定 `--data-dir`。同一本书建议一次只让一个会话写入。
- 学习目录包含个人偏好、词汇、进度、笔记和教材缓存，请放在 Git 仓库外，在两个平台都停止写入时备份。PDF 在本地解析，交给模型的片段和图片仍受平台的数据处理规则约束。
- 重新提取后，系统需要唯一匹配才能重定位。遇到歧义，请核对原文再保存。扫描版需要另行 OCR，数学符号提取异常时应查看原页。
- 命令行工具无需模型 API 密钥，教学需要 AI 平台。实际 Token 消耗取决于会话及平台。

## 开发与测试

运行 `.venv/bin/python -m unittest discover -s tests -v`。测试仅使用模拟 PDF 和临时学习档案。参阅[记忆机制](references/memory.md)、[教学规则](references/teaching.md)及[故障排查](references/troubleshooting.md)。提交问题时请使用模拟数据。

## 许可

本项目采用 [AGPL-3.0-only](LICENSE)。[PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html) 等依赖遵循各自的许可。教材由使用者自行提供。
