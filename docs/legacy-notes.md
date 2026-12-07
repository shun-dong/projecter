# 历史资料（不适用于当前版本）

## 旧版项目管理工具

简化版项目管理工具, 专注于 README 和笔记之间的匹配、差异检查与单向分发. 笔记中的项目管理过程与 [[rain cli]] 的分发配置分别维护.

## 特性

- **简化匹配**: 优先匹配 YAML front-matter 的 `project` 字段, 其次匹配文件名.
- **手动选择方向**: `diff` 展示差异, CLI 通过 `distribute` 将笔记分发到项目. 反向收集保留为 Python 模块, 不再暴露为 CLI 命令.
- **显式文件树**: `tree` 命令将文件树输出到 stdout, 用户自行复制使用.
- **Git Hook 可选**: 由用户自行配置.

## 安装

```bash
pip install -e .
```

## 配置

首次运行时会引导配置:

```bash
projecter create my-project
```

也可手动创建 `~/.config/projecter/config.json`:

```json
{
  "workspace_dir": "/path/to/workspace",
  "notes_dirs": ["/path/to/notes"]
}
```

配置键从旧版的 `project_dir` / `note_dirs` 改为 `workspace_dir` / `notes_dirs`.

## CLI 命令

```bash
# 工作空间中的项目管理
projecter create <name>              # 创建项目
projecter delete <name>              # 删除项目
projecter list                       # 列出项目
projecter tree <name>                # 输出项目文件树

# 笔记读取与差异检查
projecter view <name>                # 查看笔记
projecter diff [name] [-v]           # name 可省略, -v 显示详细差异

# 单向分发: 笔记 → 工作空间
projecter distribute [--dry-run]

# 配置和手动关联
projecter link <project> <note>
projecter config
```

反向收集不再使用 `projecter collect`, 如需调用保留的 Python 模块:

```bash
python -m projecter.collect
```

CLI 的职责包括管理工作空间项目、读取笔记、检查差异和单向分发.

## 工作流示例

```bash
# 1. 创建项目
projecter create my-app

# 2. 在 Obsidian 中编辑笔记

# 3. 检查差异
projecter diff

# 4. 将笔记分发到项目
projecter distribute
```

若需要反向收集, 先检查差异, 再单独调用 `python -m projecter.collect`.

## 匹配机制

1. 优先匹配 YAML front-matter 的 `project` 字段.
2. 其次匹配不含 `.md` 的文件名.
3. 出现歧义时打印警告, 由用户处理.

## 与旧版的区别

| 功能 | 旧版 | 新版 |
|---|---|---|
| 匹配 | `!` 前缀文件名 | YAML `project` 字段优先 |
| 同步 | `sync` 自动双向 | `diff` + 手动选择方向 |
| 冲突 | 自动合并 | 只打印消息 |
| 文件树 | 自动插入 README | `tree` 命令, 用户复制 |
| Git Hook | 计划集成 | 用户自行处理 |
| 配置命名 | `project_dir` / `note_dirs` | `workspace_dir` / `notes_dirs` |
| Collect | 暴露在 CLI | 隐藏 CLI 入口, 保留 Python 模块 |
| View | 无 | 新增读取笔记的命令 |

## 项目结构

```text
src/projecter/
├── __init__.py
├── __main__.py
├── cli.py          # CLI 命令
├── scanner.py      # 工作空间和笔记扫描
├── matcher.py      # 匹配逻辑
├── collect.py      # 工作空间 → 笔记, CLI 中隐藏
├── distribute.py   # 笔记 → 工作空间
└── diff.py         # 差异检测
```

## License

MIT

projecter
├── [README.md](C:/Users/liuSu/Projects/projecter/README.md)
├── [.git/](C:/Users/liuSu/Projects/projecter/.git)
└── [projecter.py](C:/Users/liuSu/Projects/projecter/projecter.py)


## 资源

### 0. README 生成脚本


本项目用于为 project 目录下的每个非空子项目自动生成和维护结构化的 `README.md` 文件，内容包括：

- 自动补充 YAML front-matter（项目名、标签）
- 展示项目一级文件树结构，并为所有文件/文件夹生成相对 Markdown 链接
- 保持已有 `README.md` 内容不被破坏，仅增补必需内容

同时拉取所有的project的readme文件到指定目录, 同步该目录下的修改到project目录

**旧脚本用法**

配置 `update_readme.py` 脚本中的 `PROJECT_DIR`, `TARGET_READMES_DIR` 路径为自己的 project 目录。

你可以在每个 `README.md` 的 YAML front-matter 中补充标签，简介部分写明项目内容，便于个人或团队管理和检索。

**早期 CLI 规划**
- [ ] clone url
- [ ] create name
- [ ] delete name
- [ ] sync
- [ ] list
- [ ] tree name
