该项目定时渲染 SunsetWx 原版网页，用于桂林朝霞、晚霞预测。

每隔约 6 小时由 GitHub Actions 自动执行：打开 sunsetwx.com，以桂林坐标（25.3°N, 110.3°E）、北京时间 24 小时制显示，把晚霞和朝霞两块地图放大并居中到中国大陆，截取原版网页（不含「What the maps show」说明区和页脚），连同桂林日落、日出时间与网站提供的 Forecast data from 信息通过邮件推送，邮件正文内嵌原版网页截图。

每次运行还会访问 https://alpenglowapp.com/forecasts/sunset/guilin-16-cn 现场读取桂林当日日落评分（如 58%），放在邮件 SunsetWx 标题之前。该站由 Cloudflare Managed Challenge 保护，GitHub Actions 出口 IP 会被拦截（403）；若需显示评分，请在 Settings -- Secrets and variables -- Actions 中新增 Secret `ALPENGLOW_PROXY`，填入一个能正常访问该页面的 HTTP/HTTPS 代理（格式 `http://user:pass@host:port`，无认证则 `http://host:port`）。未配置或访问失败时评分行留空，不影响 SunsetWx 主流程。

如需添加推送邮箱，点击 Settings -- Secrets and variables -- Actions -- SMTP To
格式为：邮箱1,邮箱2,邮箱3  邮箱之间采用 “英文逗号隔开”！

其余所需 Secrets：SMTP_HOST、SMTP_PORT、SMTP_SENDER、SMTP_PASS。

手动触发：Actions -- SunsetWx 霞光预报推送 -- Run workflow。

注：网站改版后，脚本中按屏幕百分比标定的放大居中坐标（WORLD_CHINA / MID_CHINA / FINAL_CHINA）可能需要重新标定。
