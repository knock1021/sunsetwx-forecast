该项目定时渲染 SunsetWx 原版网页，用于桂林朝霞、晚霞预测。

每隔约 6 小时由 GitHub Actions 自动执行：打开 sunsetwx.com，以桂林坐标（25.3°N, 110.3°E）、北京时间 24 小时制显示，把晚霞和朝霞两块地图放大并居中到中国大陆，截取原版网页（不含「What the maps show」说明区和页脚），连同桂林日落、日出时间与预报帧信息通过邮件推送，完整原图作为附件。

如需添加推送邮箱，点击 Settings -- Secrets and variables -- Actions -- SMTP To
格式为：邮箱1,邮箱2,邮箱3  邮箱之间采用 “英文逗号隔开”！

其余所需 Secrets：SMTP_HOST、SMTP_PORT、SMTP_SENDER、SMTP_PASS。

手动触发：Actions -- SunsetWx 霞光预报推送 -- Run workflow。

注：网站改版后，脚本中按屏幕百分比标定的放大居中坐标（WORLD_CHINA / MID_CHINA / FINAL_CHINA）可能需要重新标定。
