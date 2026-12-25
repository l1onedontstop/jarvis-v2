# Git hooks

## 启用

每个克隆跑一次：

```bash
git config core.hooksPath .githooks
```

Windows 上用 Git Bash 跑同样一条命令。

## pre-commit

扫描暂存区里的 `*.sh` / `*.command`，如果可执行位是 `100644`（Windows 提交很容易把它冲成这个），自动改回 `100755`。

背景：Windows 的 git 不记 filemode，那边提交过一次改动后，Mac/Linux 拉下来 `./scripts/start.sh` 会 `permission denied`。
