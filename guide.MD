# 🚀 AutopayBot: 0 dan Serverga O'rnatish Qo'llanmasi (Deploy Guide)

Ushbu qo'llanma orqali siz hech qanday murakkab dasturlash bilimlarisiz, toza serverga (VPS) o'z to'lov tizimingizni noldan o'rnatib olishingiz mumkin. Loyihamiz rasmiy **PyPI** paketi sifatida chiqarilgani sababli, o'rnatish jarayoni juda osonlashgan.

---

## 1. Talab qilinadigan narsalar (Prerequisites)
Boshlashdan oldin sizda quyidagilar bo'lishi kerak:
- **VPS Server**: Ubuntu 22.04 yoki 24.04 operatsion tizimi o'rnatilgan server. (Kamida 1GB RAM, 10GB Xotira).
- **Telegram API ID va Hash**: [my.telegram.org](https://my.telegram.org/) saytidan olinadi.
- **Bot Token**: @BotFather orqali yaratilgan asosiy (Management) bot tokeni.
- **Cloudflare Tunnel Token** (ixtiyoriy, lekin qat'iy tavsiya etiladi): Domen ulash va HTTPS ta'minlash uchun.
- **Admin ID**: Telegramingizdagi shaxsiy ID raqamingiz.

---

## 2. Serverga ulanish va tayyorgarlik

O'z kompyuteringiz terminalini (yoki PuTTY) oching va serverga SSH orqali ulaning:
```bash
ssh root@<server_ip_manzili>
```
*(Parol so'ralsa, kiritasiz. Parol yozganda ekranda ko'rinmaydi, bu normal holat).*

### 2.1. Serverni yangilash va kerakli dasturlarni o'rnatish
Serverga kirgach, eng birinchi qilinadigan ish tizimni yangilash va Docker'ni o'rnatish:
```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3-pip docker.io docker-compose-v2
```

---

## 3. Loyihani o'rnatish (PyPI orqali)

Biz loyihani to'g'ridan-to'g'ri Python'ning rasmiy paketlar omboridan tortib olamiz. Serverda Github'dan hech narsa ko'chirish shart emas.

```bash
# Autopaybot ni global miqyosda o'rnatish
pip3 install autopaybot
```

*(Agar Ubuntu 24.04 da "externally-managed-environment" xatosi chiqsa, bunday o'rnating: `pip3 install autopaybot --break-system-packages`)*

O'rnatilganligini tekshirish uchun quyidagi buyruqni bering:
```bash
autopay --help
```
Agar menyu chiqsa, demak hammasi zo'r!

---

## 4. Loyihani Deploy (Konfiguratsiya) qilish

Endi bot ishlashi uchun toza jild (papka) yaratib, o'sha yerda ishlaymiz:

```bash
mkdir ~/avto_payment_bot
cd ~/avto_payment_bot
```

Endi eng sehrli buyruqni ishga tushiramiz. Bu buyruq sizdan kerakli barcha API kalitlarni so'raydi va o'zi serveringizda Docker va Nginx uchun hamma fayllarni tayyorlab beradi:

```bash
autopay deploy
```

**Bu buyruq ishga tushganda quyidagilarni so'raydi:**
1. `Enter TELEGRAM_API_ID`: My.telegram.org dan olgan ID ni yozing.
2. `Enter TELEGRAM_API_HASH`: My.telegram.org dan olgan Hash'ni yozing.
3. `Enter MANAGEMENT_BOT_TOKEN`: BotFather dan olgan token.
4. `Enter ADMIN_TELEGRAM_IDS`: O'zingizning Telegram ID'ingiz.
5. `Enter ENCRYPTION_KEY`: Shunchaki *Enter* bossangiz, tizim o'zi o'ta kuchli kalit yaratib oladi.
6. `Enter CLOUDFLARE_TUNNEL_TOKEN`: Cloudflare'dagi Zero Trust sahifasidan olgan uzun token.

Ushbu qadamni tugatgach, jildingizda `docker-compose.yml`, `.env` va `nginx/` fayllari paydo bo'ladi.

---

## 5. Loyihani ishga tushirish (Start)

Hammasi tayyor! Endi Docker orqali tizimni to'liq ishga tushiramiz:

```bash
docker compose up -d
```

*(Bu buyruq barcha kerakli dasturlarni (PostgreSQL bazasi, API server, Bot Worker, Nginx va Cloudflare Tunnel) yuklab oladi va orqa fonda ishga tushiradi).*

### Holatni tekshirish
Hammasi yaxshi ishlaganini ko'rish uchun loglarni tekshiring:
```bash
docker compose logs -f
```
*(Loglardan chiqib ketish uchun `CTRL + C` bosasiz).*

---

## 6. Ma'lumotlar bazasini yangilash (Migration)
Yangi versiyalar chiqqanda yoki ilk marta o'rnatganda bazani to'g'ri holatga keltirish muhim:
```bash
autopay upgrade
```

---

## 🎉 Tabriklaymiz!
Tizim 100% ishga tushdi!
Endi bemalol o'zingizning botingizga kirib `/start` ni bosishingiz va merchantlarni (mijozlarni) boshqarishni boshlashingiz mumkin. 

### Foydali buyruqlar:
- **Botlarni o'chirish:** `docker compose down`
- **Tizimni qayta ishga tushirish:** `docker compose restart`
- **Paketni eng yangi versiyaga yangilash:** `pip3 install --upgrade autopaybot`
