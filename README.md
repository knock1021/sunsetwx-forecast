该项目定时渲染 SunsetWx 原版网页，用于桂林朝霞、晚霞预测。

每隔约 6 小时由 GitHub Actions 自动执行：打开 sunsetwx.com，以桂林坐标（25.3°N, 110.3°E）、北京时间 24 小时制显示，把晚霞和朝霞两块地图放大并居中到中国大陆，截取原版网页（不含「What the maps show」说明区和页脚），连同桂林日落、日出时间与网站提供的 Forecast data from 信息通过邮件推送，邮件正文内嵌原版网页截图。

每次运行还会实时调用 sunset-predictor API（`https://sunset-predictor.com/api/v1/predict`，桂林坐标 25.2819, 110.2864）读取晚霞（`type=sunset`）与朝霞（`type=sunrise`）质量评分，分别作为 data1、data2。邮件主题按 `🌅xx% Sunset xx% Sunrise 霞光预测Git — YYYY/MM/DD HH:MM` 生成，正文只有一段渐变背景文字区，依次为 `桂林 Forecast data from Alpenglow`、`xx% Sunset  xx% Sunrise`（同一行，前两行 15px 且不换行）、`YYYY/MM/DD HH:MM`（15px 加粗，无 UTC+8）、白色字体的 `桂林 Forecast data from SunsetWx` 与网站提供的 `Forecast data from ...`；不再显示日落/日出时间文字。若 API 不可用，则回退尝试 Alpenglow 桂林日落/日出页（https://alpenglowapp.com/forecasts/sunset/guilin-16-cn 与 https://alpenglowapp.com/forecasts/sunrise/guilin-16-cn），该站受 Cloudflare Managed Challenge 保护，Actions 出口 IP 会被拦截（403），此时再回退读取仓库根目录的 `alpenglow_score.txt` 与 `alpenglow_sunrise_score.txt`（各存一行纯百分比，如 `55%`、`54%`）。若配置了能访问 Alpenglow 的代理，可在 Secrets 中新增 `ALPENGLOW_PROXY`（格式 `http://user:pass@host:port`，无认证则 `http://host:port`）。评分读取失败不影响 SunsetWx 主流程。

邮件底部还列出 SkyCandy 和 SunriseSunset.io 的桂林当天日落、日出评分，统一按北京时间核对日期。SkyCandy 页面在事件过后会显示下一次预报，工作流会留存提前读到的分数。后续邮件使用同一事件日期的分数并标为「同日留存」。当日没有有效分数时显示「暂不可用」。

如需添加推送邮箱，点击 Settings -- Secrets and variables -- Actions -- SMTP To
格式为：邮箱1,邮箱2,邮箱3  邮箱之间采用 “英文逗号隔开”！

其余所需 Secrets：SMTP_HOST、SMTP_PORT、SMTP_SENDER、SMTP_PASS、SUNSET_API_KEY（sunset-predictor 的 `x-api-key`）。

手动触发：Actions -- SunsetWx 霞光预报推送 -- Run workflow。勾选「仅采集预报并更新缓存」可在日志里核对两家评分，跳过截图和邮件发送。

注：网站改版后，脚本中按屏幕百分比标定的放大居中坐标（WORLD_CHINA / MID_CHINA / FINAL_CHINA）可能需要重新标定。
