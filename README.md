# CIEE Connect İş Takip Botu

Tamamen ücretsiz, kredi kartı istemez, bilgisayarının açık olması gerekmez.
Her **~5 dakikada bir** CIEE Connect'e bakar. Yeni bir işveren ya da pozisyon çıkınca
Telegram'a şöyle bir mesaj atar:

```
🧹 Yeni housekeeper ilanı!

🏢 Xanterra Yellowstone National Park
📍 Yellowstone National Park, Wyoming

🧹 Roosevelt Lodge Housekeeper
💵 $15.70/saat · en az 40 saat/hafta → ~$628/hafta
🏠 Housing $30/hafta
📊 17 hafta: $10,676 − vergi $1,068 − housing $515 − yaşam $1,700 − travel $3,000 − program $5,000 = −$607
❌ Hedefe $9,607 eksik → haftada ~43 saat ikinci iş ($15/saat) lazım, toplam ~83 saat/hafta ⚠️

🔴 İkinci iş zor
büyük şehir uzak, her şey araç gerektiriyor, milli park içinde

🔗 İlanı aç
```

- **Saat ve haftalık maaş** CIEE'nin pozisyon ayrıntısında yazan "Weekly Average Minimum
  Hours" ve "Weekly Estimated Wage" bilgilerinden alınır. Yazmıyorsa 35 saat varsayılır.
- **Housing**, ilandaki haftalık ücret artı faturalardır.
- **Vergi** kaba bir tahmindir: J-1 için federal vergi (standart indirim yok) artı eyalet
  vergisi (vergisiz eyaletlerde 0, diğerlerinde %4).
- **İkinci iş puanı** (🟢/🟡/🔴): büyük şehre uzaklık, yürüme mesafesinde restoran/AVM,
  ilanda "second job" geçmesi, esnek saat, toplu taşıma, bisiklet.
- Housekeeping ilanları 🧹, uygun konumdakiler 🔥🔥 ile işaretlenir.
- **Telegram komutları:** `/liste` (tüm pozisyonlar, 4 ay sonu tahminine göre sıralı),
  `/hepsi` (tüm ilanlar ayrıntılı), `/durum`. Cevap en fazla birkaç dakika içinde gelir.
- Her sabah 10'da "çalışıyorum" mesajı atar. Gelmezse bir sorun var demektir.

---

## Kurulum (~20 dk)

### 1. Telegram botu

1. Telegram'da **@BotFather** → `/newbot` → isim ver → **token**'ı kopyala.
2. Yeni botuna "selam" yaz.
3. Tarayıcıda aç: `https://api.telegram.org/botTOKEN/getUpdates`
   → `"chat":{"id":123456789` içindeki sayı senin **chat ID**'n.

Beslenme botundan ayrı bir bot aç (komutlar `getUpdates` ile okunuyor, webhook'lu bir
botla çakışır).

### 2. GitHub reposu (public)

1. GitHub → **New repository** → isim: `ciee-bot` → **Public** → Create.
   > Neden public? Private repolarda Actions ayda 2000 dakika ile sınırlı, 5 dakikada bir
   > çalışmak buna sığmaz. Public repolarda sınır yok. Görünen tek şey kod. Şifreler
   > Secrets'ta, CIEE oturumun ve ilan verileri **şifreli** duruyor, loglara kişisel
   > bilgi yazılmıyor.
2. Dosyaları yükle (`.github/workflows/ciee.yml` yolu aynen kalmalı):
   ```bash
   cd ciee-bot
   git init && git add . && git commit -m "ilk sürüm" && git branch -M main
   git remote add origin https://github.com/KULLANICI_ADIN/ciee-bot.git
   git push -u origin main
   ```

### 3. Secrets

Repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Değer |
|---|---|
| `CIEE_USERNAME` | Beacon kullanıcı adın |
| `CIEE_PASSWORD` | Beacon şifren |
| `TELEGRAM_BOT_TOKEN` | BotFather token'ı |
| `TELEGRAM_CHAT_ID` | chat ID |
| `DATA_KEY` | Uzun rastgele bir şifre (veriyi şifrelemek için). PowerShell'de `[guid]::NewGuid().ToString() + [guid]::NewGuid().ToString()` çalıştırıp çıkanı yapıştırabilirsin |

### 4. İlk çalıştırma

Repo → **Actions** → (gerekirse "I understand… enable" butonuna bas) → **CIEE kontrol**
→ **Run workflow**. 1-2 dakika içinde Telegram'a "✅ CIEE botu çalışıyor!" ve şu anki
tüm ilanlar gelir.

### 5. Her 5 dakikada bir tetikleme (cron-job.org)

GitHub'ın kendi zamanlayıcısı sık çalışmalarda 10-30 dk gecikebiliyor. Bu yüzden
tetiklemeyi ücretsiz cron-job.org yapacak.

**a) GitHub token:** GitHub → sağ üst profil → **Settings → Developer settings →
Personal access tokens → Fine-grained tokens → Generate new token**
- Expiration: 90 gün
- Repository access: **Only select repositories** → `ciee-bot`
- Permissions → Repository permissions → **Actions: Read and write**
- Generate → token'ı kopyala (`github_pat_...`)

**b) cron-job.org:** https://cron-job.org → ücretsiz hesap aç → **Create cronjob**
- URL: `https://api.github.com/repos/KULLANICI_ADIN/ciee-bot/actions/workflows/ciee.yml/dispatches`
- Execution schedule: **Every 5 minutes**
- **Advanced** sekmesi:
  - Request method: **POST**
  - Headers:
    - `Authorization` : `Bearer github_pat_...`
    - `Accept` : `application/vnd.github+json`
    - `X-GitHub-Api-Version` : `2022-11-28`
  - Request body: `{"ref":"main"}`
- Kaydet → **Test run**: cevap **204** dönerse tamam. Actions sekmesinde yeni bir
  çalışma başladığını göreceksin.

Bitti. Artık her 5 dakikada bir kontrol ediliyor. CIEE'ye her seferinde yeniden giriş
yapılmıyor, oturum şifreli olarak saklanıp tekrar kullanılıyor.

---

## Hesap ayarları (isteğe bağlı)

Repo → Settings → Secrets and variables → Actions → **Variables** sekmesi:

| Variable | Varsayılan | Açıklama |
|---|---|---|
| `WORK_WEEKS` | `17` | Çalışma süresi (hafta) |
| `LIVING_PER_WEEK` | `100` | Housing hariç haftalık yaşam gideri ($) |
| `TRAVEL_COST` | `3000` | Travel bütçesi |
| `PROGRAM_COST` | `5000` | Programa/işe harcadığın para |
| `GOAL` | `9000` | 4 ayın sonunda cebinde kalmasını istediğin para |
| `SECOND_JOB_WAGE` | `15` | Hesaplamada ikinci iş için varsayılan saatlik ücret |
| `TARGET_KEYWORDS` | housekeep, room attendant, cleaner… | 🧹 ile işaretlenecek pozisyonlar |
| `FULL_REFRESH_MIN` | `15` | Mevcut işverenlerdeki yeni pozisyonlar için tarama aralığı (dk) |

## Sorun çıkarsa

- Bot hata verirse Telegram'a ⚠️ mesajı ve botun o an gördüğü sayfanın ekran
  görüntüsü gelir (en fazla 3 saatte bir). Düzelince ✅ yazar.
- CIEE şifreni değiştirirsen `CIEE_PASSWORD` secret'ını güncelle.
- cron-job.org "401" ya da "404" veriyorsa token'ı veya URL'deki kullanıcı/repo adını
  kontrol et. Token süresi dolunca (90 gün) yenisini oluşturup header'ı güncelle.
- Hepsini durdurmak için: cron-job.org'da işi kapat, GitHub'da Actions → CIEE kontrol →
  "…" → Disable workflow.

## Not

GitHub Actions aslında yazılım projeleri için tasarlanmış. Bu tür kişisel otomasyonlar
çok yaygın ama teorik olarak GitHub repo'nun Actions'ını kısıtlayabilir. Birkaç aylık
kullanım için risk düşük. Olursa haber ver, başka bir yol buluruz.
