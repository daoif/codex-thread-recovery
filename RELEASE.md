# 发布指南

本文档用于维护者发布 `codex-thread-recovery`。面向用户的使用说明见 `README.md`。

## 发布前检查

1. 更新版本号：
   - `scripts/codex_thread_recovery.py` 中的 `__version__`
   - `README.md` 顶部的 `Version`
2. 确认没有隐私或本机路径：

   ```bash
   python scripts/check_release_clean.py
   ```

3. 确认没有缓存或本地数据：

   ```bash
   git status --short
   git ls-files
   ```

4. 运行基础验证：

   ```bash
   python scripts/codex_thread_recovery.py --version
   python scripts/codex_thread_recovery.py --help
   python scripts/codex_thread_recovery.py recent --limit 1
   ```

## Git tag 发布

建议版本标签格式：

```bash
git tag v0.1.0
git push origin main
git push origin v0.1.0
```

## 打包 zip

建议从干净 Git 工作树打包，避免带入 `.git`、缓存或本地 Codex 数据。

使用 Git 归档：

```bash
git archive --format=zip --prefix=codex-thread-recovery/ -o codex-thread-recovery-v0.1.0.zip v0.1.0
```

用户下载后，把压缩包中的 `codex-thread-recovery/` 目录放入自己的 Codex skills 目录即可。

## 说明

- 可以直接在本目录创建 Git 仓库；Codex skill 发现机制主要读取 `SKILL.md` 和按需使用资源文件，不会把 `.git/` 当成 skill 指令读取。
- 发布压缩包时不要把 `.git/` 放进去；使用 `git archive` 可以天然避免这个问题。
- 如需公开发布，建议补充许可证文件后再发第一个正式版本。
