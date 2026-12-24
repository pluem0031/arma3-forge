<div align="center">

<img src="docs/arawan_11zon.png" alt="Arawan Special Force (A.W.S.F.)" width="200">

# Arma Forge

### by Arawan Special Force (A.W.S.F.)

**Arma 3 server manager for Windows and Linux**

[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)
![Windows | Linux](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-informational)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB)

</div>

A self-hosted web panel to install and update an Arma 3 dedicated server with SteamCMD,
manage Steam Workshop mods (with daily auto-update), server profiles, missions, and post mission scoreboards to Discord.
Pure Python, no dependencies.

หน้าเว็บสำหรับจัดการเซิร์ฟ Arma 3 รันได้ทั้ง Windows และ Linux ทำตามแนวทางของ [FASTER](https://github.com/Foxlider/FASTER) (ต้นฉบับใช้ GPL-3.0)
เขียนด้วย Python ล้วน ไม่ต้องลงแพ็กเกจเพิ่ม (ใช้ Python 3.12 ขึ้นไป)

## ฟีเจอร์
- 🖥️ **ติดตั้งและอัปเดตเซิร์ฟ Arma 3** ผ่าน SteamCMD จากหน้าเว็บ เลือก branch ได้ (stable, creatordlc, contact, profiling หรือกำหนดเอง) รองรับ Steam Guard และดูผลการทำงานสดๆ
- 🧩 **จัดการม็อด Steam Workshop** เพิ่มด้วย ID หรือลิงก์ นำเข้า preset (.html) จาก Arma 3 Launcher ได้ เพิ่มม็อด local ได้ มีแถบแสดงความคืบหน้าตอนโหลด และปุ่มเช็ก/อัปเดตม็อด
- ⏰ **อัปเดตม็อดอัตโนมัติทุกวัน** เช็ก Workshop ตามเวลาที่ตั้งแล้วโหลดม็อดที่อัปเดตให้เอง รอจนเซิร์ฟที่ใช้ม็อดนั้นไม่มีผู้เล่นออนไลน์ค่อยรีสตาร์ท และแจ้งเข้า Discord ว่าม็อดไหนอัปเดต
- ⚙️ **โปรไฟล์เซิร์ฟหลายตัว** ตั้งค่า server.cfg, basic.cfg, ความยาก, Headless Client และพารามิเตอร์การเปิดเซิร์ฟผ่านฟอร์ม หรือแก้ไฟล์ config เองก็ได้ เปิด/ปิดเซิร์ฟและดู RPT log จากหน้าเว็บ
- 🗺️ **อัปโหลดและดาวน์โหลดมิชชั่น (.pbo)** จากเบราว์เซอร์ มีแถบความคืบหน้าตอนอัปโหลด และถามก่อนเขียนทับไฟล์ชื่อซ้ำ
- 📊 **หน้าสถานะเซิร์ฟ** แสดงชื่อเซิร์ฟ แมพ จำนวนผู้เล่น และเวลาที่เปิดมาแล้ว
- 🏆 **ส่งสกอร์บอร์ดเข้า Discord** อัตโนมัติเมื่อจบมิชชั่น อ่านจาก server log (ใช้ไฟล์ OCAP สำรองถ้าไม่มีใน log) เป็นการ์ดสีสันอ่านง่าย
- 🔐 **ล็อกอินด้วย Steam** เฉพาะ SteamID ที่อยู่ในรายชื่อแอดมิน มีรหัสผ่านสำรองของเจ้าของ และหน้าตั้งค่าครั้งแรกที่ต้องใช้ Setup code
- 🤖 **API สาธารณะสำหรับบอท** (อ่านอย่างเดียว) ดูสถานะเซิร์ฟ ผู้เล่น และม็อดที่ใช้อยู่ ใช้ API key ได้ถ้าบอทอยู่คนละเครื่อง
- 📥 **นำเข้าข้อมูลจาก FASTER** ทั้งการตั้งค่า รายการม็อด และโปรไฟล์เซิร์ฟ
- 🐧 **รันได้ทั้ง Windows และ Linux/VPS** มีสคริปต์ให้เปิดเองตอนบูต (Windows และ systemd บน Linux)

```
git clone https://github.com/pluem0031/arma3-forge.git
```

## ตั้งค่าครั้งแรก (ทุกระบบ)
1. เปิดโปรแกรม (`start.bat` บน Windows, `./start.sh` บน Linux) คอนโซลจะแสดงที่อยู่เว็บ เช่น
   `http://<IP เครื่อง>:8090` และ **Setup code** แบบใช้ครั้งเดียว (ดูย้อนหลังได้ใน `data/arma-forge.log`)
2. เปิดเว็บ จะเจอหน้า "ตั้งค่าครั้งแรก" ใส่ Setup code แล้วเลือกอย่างใดอย่างหนึ่ง:
   - ตั้งชื่อผู้ใช้และรหัสผ่านเจ้าของ (อย่างน้อย 10 ตัว) หรือ
   - กด "ใช้บัญชี Steam ของฉันเป็นเจ้าของ"
3. เพิ่มแอดมินด้วย SteamID ในหน้า **Admins** คนที่ล็อกอินด้วย Steam ได้มีแค่เจ้าของกับ SteamID ที่เพิ่มไว้เท่านั้น
   (ตั้งรหัสผ่านไว้แล้ว ผูก Steam ของเจ้าของเพิ่มได้ที่หน้า Admins)
4. ตั้งพอร์ตเว็บ, address ที่ฟัง, โดเมน และ API key ของบอทได้ที่ **Settings > Web access**

Setup code จะเปลี่ยนใหม่ทุกครั้งที่รีสตาร์ต และใช้ไม่ได้อีกเมื่อมีเจ้าของแล้ว
ถ้าเข้าเว็บไม่ได้เลย ตั้งรหัสเจ้าของทางคอนโซลได้ด้วย `setup-password.bat` / `./setup-password.sh`

Steam login ไม่ต้องใช้ Steam Web API key หรือบัญชีของใคร ใช้ได้ทั้งผ่าน `http://<IP>:<พอร์ต>` ของเครื่องตรงๆ,
localhost และโดเมนที่ใส่ไว้ใน Settings > Web access (ที่อยู่ที่ใช้ตอนตั้งค่าครั้งแรกจะถูกจำไว้ให้เอง)

## เริ่มใช้งานบน Windows
1. ดับเบิลคลิก `start.bat` แล้วทำตาม "ตั้งค่าครั้งแรก" ด้านบน
2. ให้เปิดเองตอนบูต (ไม่ต้องล็อกอิน Windows): เปิด PowerShell แบบ Administrator แล้วรัน
   `powershell -ExecutionPolicy Bypass -File .\install-autostart.ps1`

## เริ่มใช้งานบน Linux
1. `chmod +x *.sh` แล้วรัน `./start.sh` แล้วทำตาม "ตั้งค่าครั้งแรก" ด้านบน
2. ให้เปิดเองตอนบูต: `sudo ./install-systemd.sh` (ถอนด้วย `sudo ./install-systemd.sh --remove`)
   Setup code และ log ดูได้ด้วย `journalctl -u arma-forge -f`
3. ต้องมีแพ็กเกจ 32-bit ที่ SteamCMD ใช้ เช่น Debian/Ubuntu: `sudo dpkg --add-architecture i386 && sudo apt install lib32gcc-s1`

## ติดตั้งบน VPS
1. ติดตั้ง Python 3.12+ และ git แล้ว `git clone` repo นี้ (แนะนำให้ใช้ user ธรรมดา ไม่ใช่ root)
2. `./start.sh` (หรือ `sudo ./install-systemd.sh` ให้รันตลอด) เว็บจะฟังที่ `0.0.0.0:8090` เป็นค่าเริ่มต้น
3. เปิดพอร์ตที่ไฟร์วอลล์ ทั้งของเครื่องและของผู้ให้บริการ VPS (security group / firewall ในหน้าควบคุม)
   - เว็บ: TCP 8090 (หรือพอร์ตที่ตั้งไว้) เช่น `sudo ufw allow 8090/tcp`
   - เซิร์ฟ Arma: UDP พอร์ตเกมถึง +4 เช่น `sudo ufw allow 2302:2306/udp`
   - Windows: `New-NetFirewallRule -DisplayName "Arma Forge" -Direction Inbound -Protocol TCP -LocalPort 8090 -Action Allow`
4. เปิด `http://<IP ของ VPS>:8090` แล้วตั้งค่าครั้งแรกด้วย Setup code จากคอนโซล

> **ควรใช้ HTTPS ถ้าเปิดเว็บสู่อินเทอร์เน็ต** เว็บนี้สั่งรันโปรแกรมบนเครื่องได้ และ HTTP ธรรมดาส่งรหัสผ่านกับ cookie แบบไม่เข้ารหัส
> วิธีที่แนะนำ: ตั้ง Listen address เป็น `127.0.0.1` แล้ววาง reverse proxy ที่ทำ HTTPS ให้ (เช่น Caddy: `caddy reverse-proxy --from panel.example.com --to localhost:8090`
> หรือ nginx + Let's Encrypt) หรือใช้ Cloudflare Tunnel / Tailscale จากนั้นใส่โดเมนใน Settings > Web access
> ถ้าไม่มีโดเมน อย่างน้อยให้จำกัด IP ที่เข้าพอร์ตเว็บได้ที่ไฟร์วอลล์

## API สาธารณะสำหรับบอท
`GET /api/public/servers` (เซิร์ฟ สถานะ ภารกิจ ผู้เล่น ม็อด) และ `GET /api/public/active-mods` (ม็อดของเซิร์ฟที่เปิดอยู่) อ่านอย่างเดียว
- เรียกจากเครื่องเดียวกันที่ `http://127.0.0.1:<พอร์ต>` ได้เลย ไม่ต้องใช้คีย์
- เรียกจากเครื่องอื่น: สร้าง Public API key ใน Settings > Web access แล้วส่ง header `Authorization: Bearer <key>`

ความต่างบน Linux:
- SteamCMD ใช้ `steamcmd.sh` (ปุ่ม Install SteamCMD จะโหลดตัว Linux ให้เอง)
- ตัวเซิร์ฟคือ `arma3server_x64` (โปรไฟล์ที่ตั้ง `arma3server_x64.exe` ไว้จะถูกแปลงชื่อให้เอง)
- ลิงก์ `@ม็อด` ใช้ symlink แทน junction
- log ของเซิร์ฟ (RPT) จะถูกเก็บเป็นไฟล์ `arma3server_*.rpt` ในโฟลเดอร์โปรไฟล์ เพราะเซิร์ฟ Linux พิมพ์ RPT ออกหน้าจอแทนการเขียนไฟล์
- รหัส Steam และ webhook เข้ารหัสด้วยคีย์ใน `data/secret.key` (สิทธิ์ 600) แทน Windows DPAPI
  ค่าที่บันทึกไว้บน Windows ต้องกรอกใหม่บน Linux
- เซิร์ฟ Arma บน Linux ต้องการชื่อไฟล์ม็อดเป็นตัวพิมพ์เล็ก ม็อดบางตัวที่มีตัวพิมพ์ใหญ่ในชื่อ `.pbo` อาจโหลดไม่ขึ้น

## เอาขึ้น GitHub
`data/` และ `steamcmd/` อยู่ใน `.gitignore` แล้ว เพราะมีข้อมูลลับ ดูรูปแบบไฟล์ตั้งค่าได้ที่ `examples/`

## หน้าต่าง ๆ (เหมือน FASTER)
| หน้า | ใช้ทำอะไร |
|---|---|
| Server Status | ดูสถานะเซิร์ฟทุกตัว จำนวนผู้เล่น แมพ เวลาที่เปิดมาแล้ว ปุ่มเปิด/ปิดเซิร์ฟ |
| Steam Updater | ติดตั้ง SteamCMD, ล็อกอิน Steam (รองรับ Steam Guard), ติดตั้งหรืออัปเดตเซิร์ฟ (เลือก branch ได้) และดูผลการทำงานสด ๆ |
| Arma Mods | เพิ่มม็อดจาก Workshop หรือม็อด local, นำเข้า preset ของ Launcher, เช็ก/อัปเดตม็อด, ตั้งอัปเดตอัตโนมัติรายวัน, Purge & reinstall, ลบม็อดที่ไม่ได้ใช้ |
| Missions | อัปโหลดไฟล์มิชชั่น `.pbo` เข้าโฟลเดอร์ `mpmissions` และดาวน์โหลดไฟล์ที่มีอยู่ |
| Scoreboard | ตั้ง Discord webhook และส่งสกอร์บอร์ดเมื่อจบมิชชั่น (อัตโนมัติ หรือกดส่งเอง) |
| Profiles | แท็บ Profile / Mods / Missions / Server / Performance / Config files / Server log (RPT) |
| Admins | เพิ่ม/ลบแอดมินด้วย SteamID (เจ้าของเท่านั้น) |
| Logs | ดู log ของโปรแกรม |
| Settings | นำเข้าข้อมูลจาก FASTER, ตั้งโฟลเดอร์ม็อด local, พอร์ต/โดเมนของเว็บ และ Public API key |

- **Save** สร้างไฟล์ `Servers\_<id>\server_config.cfg`, `server_basic.cfg` และ `users\_<id>\_<id>.Arma3Profile` (ใช้โครงสร้างเดียวกับ FASTER)
- **Launch** เปิดเซิร์ฟด้วยไฟล์ที่ Save ไว้ล่าสุด สร้างลิงก์ `@ม็อด` เข้าโฟลเดอร์เซิร์ฟ และเปิด Headless Client ด้วยถ้าตั้งไว้
- แท็บ Config files แก้ไฟล์ config เองได้ (manual edit) เหมือนช่อง output ใน FASTER
  แก้ค่าในฟอร์มแล้ว Save จะแก้เฉพาะบรรทัดของค่านั้นในข้อความให้ และมีตารางบอกค่าที่ฟอร์มไม่ตรงกับที่เซิร์ฟใช้จริง
- ม็อดที่เซิร์ฟกำลังใช้อยู่จะไม่ถูกแตะ: ลบ เปลี่ยนชื่อ หรือโหลดใหม่ต้อง Stop เซิร์ฟก่อน ส่วนอัปเดตที่โหลดเสร็จแล้วจะติดตั้งให้ตอน Launch ครั้งหน้า
- แอดมินแก้โปรไฟล์ได้ ยกเว้น Server File, Extra command line arguments และ -bePath (เจ้าของเท่านั้น)

## โหลดม็อดไม่สำเร็จ
- `No Connection` พร้อมข้อความ `Access Denied`: บัญชี Steam ที่ตั้งไว้ไม่ได้เป็นเจ้าของ Arma 3 (เกมที่ยืมผ่าน Steam Family ใช้ไม่ได้) เปลี่ยนบัญชีที่หน้า Steam Updater
- `Timeout`: ม็อดใหญ่บางครั้งโหลดไม่ทัน กด Update อีกครั้งจะโหลดต่อ
- ขึ้น "รอยืนยัน Steam Guard": ใส่รหัสจากอีเมลหรือแอป Steam ในช่องใต้ Console Output หรือกดยืนยันในแอปภายใน 10 นาที

## เปิดหน้าเว็บจากนอกบ้าน
หน้าเว็บนี้สั่งรันโปรแกรมบนเครื่องได้ **อย่าเปิด port 8090 ตรง ๆ แบบ HTTP ธรรมดา** ใช้วิธีใดวิธีหนึ่งด้านล่างแทน:

1. **Cloudflare Tunnel (แนะนำ):** ได้ HTTPS ฟรี ไม่ต้องเปิด port ที่เราเตอร์
   ลง `cloudflared` แล้วชี้ tunnel ไปที่ `http://localhost:8090` ตั้ง Listen address เป็น `127.0.0.1`
   และใส่โดเมนของ tunnel ใน Settings > Web access ถ้าอยากปลอดภัยขึ้นอีก ให้ใส่ Cloudflare Access ทับอีกชั้น
2. **Tailscale:** เข้าได้เฉพาะเครื่องที่อยู่ใน Tailscale ของคุณเอง ใช้ Listen address `0.0.0.0` แล้วเข้าผ่าน IP ของ Tailscale
3. **Port forward เอง / VPS:** ใช้ reverse proxy ที่ทำ HTTPS (ดูหัวข้อ VPS) หรือใส่ไฟล์ cert/key ใน `data/web.json` (`certfile`, `keyfile`)

ระบบป้องกันที่มีให้: รหัสผ่านเก็บแบบ hash (PBKDF2 600,000 รอบ), ถ้าล็อกอินผิด 10 ครั้งใน 5 นาทีจะล็อกไว้ชั่วคราว, cookie ตั้งเป็น HttpOnly และ SameSite=Strict, กันการส่งคำขอข้ามเว็บ (CSRF) ด้วย header และเช็ก Origin, รหัส Steam เข้ารหัสด้วย Windows DPAPI (บน Linux ใช้คีย์ใน `data/secret.key`)

## ไฟล์ข้อมูล (`data\`)
- `settings.json`: path ต่าง ๆ และ Steam
- `mods.json`: รายการม็อด
- `profiles\*.json`: โปรไฟล์เซิร์ฟ
- `auth.json`: บัญชีแอดมิน
- `scoreboard.json`: ตั้งค่าสกอร์บอร์ด Discord (webhook เก็บแบบเข้ารหัส)
- `autoupdate.json`: ตั้งค่าและงานค้างของการอัปเดตม็อดอัตโนมัติ (webhook เก็บแบบเข้ารหัส)
- `web.json`: พอร์ต, address ที่ฟัง, โดเมน, HTTPS และ hash ของ Public API key (แก้ได้จากหน้า Settings)
- `arma-forge.log`: log ของโปรแกรม (เกิน 10 MB จะย้ายไปเป็น `arma-forge.log.1`)

## เครดิต
Arma Forge สร้างและดูแลโดย **Arawan Special Force (A.W.S.F.)**

แนวทางการทำงานและโครงสร้างไฟล์เซิร์ฟอ้างอิงจาก [FASTER](https://github.com/Foxlider/FASTER) โดย Foxlider (GPL-3.0)

## License
GNU General Public License v3.0 — ดูไฟล์ [LICENSE](LICENSE)
