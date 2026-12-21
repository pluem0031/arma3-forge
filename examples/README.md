# ไฟล์ตัวอย่าง

โฟลเดอร์ `data/` ไม่ได้อยู่ใน Git เพราะมี hash รหัสผ่าน SteamID ของแอดมิน webhook และ log ที่มี IP ของคนที่เข้าเว็บ
โปรแกรมจะสร้างไฟล์ที่ต้องใช้ให้เองตอนเปิดครั้งแรก ไฟล์ในโฟลเดอร์นี้มีไว้ดูรูปแบบเท่านั้น

| ไฟล์ | คัดลอกไปที่ | หมายเหตุ |
|---|---|---|
| `web.json` | `data/web.json` | `public_hosts` คือโดเมนที่ใช้เข้าผ่าน Cloudflare Tunnel ถ้าไม่ใช้ tunnel ลบทิ้งได้ |
| `settings.windows.json` / `settings.linux.json` | `data/settings.json` | ตั้งในหน้า Steam Updater ได้เหมือนกัน **รหัส Steam ให้ใส่ในหน้าเว็บเท่านั้น** ระบบจะเข้ารหัสให้ |

ไฟล์ที่ห้ามเอาขึ้น Git เด็ดขาด: `data/auth.json`, `data/admins.json`, `data/profiles/*.json`
(มีรหัสเซิร์ฟและรหัสแอดมินเกม), `data/scoreboard.json`, `data/settings.json`, `data/secret.key` และไฟล์ `*.log`
