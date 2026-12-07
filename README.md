# Projecter：本地 Markdown 单向分发

以本地 Markdown 为源，将笔记和附件分发到博客、README 或 Skill 等目标。不做反向同步，不依赖 rain 或向量服务。

## 安装和配置

在仓库中运行 `python -m pip install -e .`（建议用虚拟环境）。只有一个 CLI 入口 `projecter`，也可以用相同解释器执行 `python -m projecter`。所有命令都可以从普通终端执行，源文件和目标目录的访问由操作系统决定。

复制 [分发配置示例](distribution.example.json)，将 scope、输出和附件路径改为本机路径，存为当前用户的配置文件：

- Windows：`%LOCALAPPDATA%\projecter\distribution.json`
- Linux：`$XDG_CONFIG_HOME/projecter/distribution.json`，默认 `~/.config/projecter/distribution.json`

配置不与 rain 或老版 projecter 共享。若迁移 rain 的配置，保留 `scopes`、`default_scopes` 和 `link_maps`；如果规则显式列出要保留或删除的旧控制字段（例如 `frontmatter.remove`），也要改成新名称。省略 `remove` 时默认过滤两个新控制字段。

## 笔记格式

```yaml
---
project:
  - readme:demo
project_settings:
  blog:
    enabled: false
---
```

这个例子把笔记登记到 `readme:demo`，并禁止它通过 `blog` 分类发布，即使所在 scope 默认绑定了博客。没有笔记级覆盖时可以不写 `project_settings`。没有显式目标时沿用分类的 scope 绑定。

旧笔记请在副本中先将顶层 `rain` 和 `rain_settings` 分别改为 `project` 和 `project_settings`，不要替换正文、项目名或目标值。若已存在同名字段，请手工核对合并；`project` 需要目标字符串列表，不是旧版项目名字符串。遇到旧控制字段时，工具会报出笔记名，不会写出那篇笔记或自动改写源文件。批处理中其他有效笔记仍可继续分发。

## 使用

如果笔记的 `project` 不是字符串列表，或 `project_settings` 的类型或局部配置不合法，`list`、`diff` 和 `distribute` 会报告跳过该篇，不会退回到 scope 的默认目标。其余笔记继续处理；路径冲突、文件读写失败等仍然是错误。

```text
projecter config show
projecter public list
projecter public link "示例笔记" readme:demo
projecter public diff --all --category blog
projecter public distribute --all --category blog
```

`link` 修改源笔记的目标列表，`diff` 只预览，`distribute` 才写目标和附件。建议先检查 `diff` 的输出和退出码，再执行 `distribute`。覆盖、备份、路径冲突等检查仍然有效。脚本可在 scope 前加 `--json`。

开发测试：`python -m pip install -e ".[dev]"`，然后运行 `python -m pytest`。
