# 贡献指南

感谢你改进本插件。提交变更前请：

1. 不要提交 Pixiv refresh token、代理凭据、AstrBot 配置文件或真实 R18 图片。
2. 为行为变更增加测试，并执行 `pytest -q`。
3. 保持 provider、图片反代、内容策略和消息发送之间的接口边界。
4. 新增网络目标时必须使用明确的主机白名单，不能接受任意下载 URL。
5. 日志可记录适配器返回的 `retcode`、`status`、`message`、`wording` 诊断摘要。脱敏路径、URL、凭据及任意长数字，标准超时回包中的回复编号和时长可以保留。完整请求和图片载荷不得写入日志。
6. `tag_aliases.tsv` 使用 `alias<TAB>target` 格式；修改筛选规则后应运行
   `python scripts/build_tag_aliases.py` 重新生成，并保留第三方许可说明。

问题报告请包含 AstrBot、OneBot 11 适配器和 Python 版本，以及脱敏后的插件日志。

## 发布安装包

分支推送和 Pull Request 使用 Python 3.12 运行测试。发布时先更新 `metadata.yaml`
的 `version`、`main.py` 的 `PLUGIN_VERSION` 和 `pyproject.toml` 的 `version`，再为包含
这些改动的提交创建同版本 Git 标签并推送到 fork。例如，发布 `v1.2.1`：

```powershell
git tag -a v1.2.1 -m "v1.2.1"
git push origin refs/tags/v1.2.1
```

推送 `vX.Y.Z` 标签会运行 **Release plugin**。Python 3.12 测试和标签版本检查通过后，
GitHub Actions 会用自带的 `GITHUB_TOKEN` 发布 Release，并附上
`astrbot_plugin_pixiv_lookup_claydeck-vX.Y.Z.zip`。安装包可从 fork 的 Releases 下载后上传到 AstrBot。

也可以在 GitHub 仓库 **Actions → Release plugin → Run workflow** 手动运行：在 `tag`
输入框填写已经推送的版本标签（例如 `v1.2.1`）。流程会对该标签对应的提交运行测试，
再发布安装包；如果该版本的 Release 已存在，会用本次构建的 ZIP 替换同名附件。
