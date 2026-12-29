# Externí časovač: přehled přesně v 15:00 a 22:30

GitHub spouští naplánované běhy i o několik hodin později. Bota proto na čas
spustí bezplatná služba [cron-job.org](https://cron-job.org). Nastavuje se jednou
a zabere to asi 10 minut. Rozvrh na GitHubu zůstává jako záloha: když časovač
selže, přehled přijde později.

## 1. Přístupový klíč na GitHubu

Klíč dovolí časovači jen spouštět běhy v tomto jednom repozitáři. Neumí měnit kód
ani číst uložená hesla.

1. Přihlas se na GitHub účtem, kterému repozitář patří, a otevři
   <https://github.com/settings/personal-access-tokens/new>.
2. **Token name:** `casovac-prehled-trhu`
3. **Expiration:** zvol co nejdelší dobu a datum si zapiš do kalendáře. Po něm
   časovač přestane fungovat, dokud nevytvoříš nový klíč.
4. **Repository access:** *Only select repositories* → `market-summary-bot`
5. **Permissions → Repository permissions → Actions:** *Read and write*.
   Nic dalšího nepřidávej (*Metadata: Read-only* se zapne samo).
6. Klikni na **Generate token** a klíč (`github_pat_...`) zkopíruj. Zobrazí se
   jen jednou. Nikomu ho neposílej a neukládej ho do repozitáře, je veřejný.

Když klíč vyprší nebo ho ztratíš, v [seznamu klíčů](https://github.com/settings/personal-access-tokens)
zvol **Regenerate token** a nový klíč vlož do hlavičky `Authorization` v obou úlohách.

## 2. Úlohy na cron-job.org

1. Založ si účet na <https://console.cron-job.org/signup> a přihlas se.
2. V nastavení účtu zkontroluj časové pásmo **Europe/Prague**.
3. Klikni na **Create cronjob** a vyplň:

| Pole | Hodnota |
|---|---|
| Title | `Přehled trhu 15:00` |
| URL | `https://api.github.com/repos/lekesvojta-bot/market-summary-bot/actions/workflows/market-summary.yml/dispatches` |
| Crontab expression | `0 15 * * 1-5` (vpravo zkontroluj *Next executions*) |

4. Na kartě **Notifications** zapni upozornění, když úloha selže.
5. Na kartě **Advanced** nastav (metodu dřív než tělo požadavku):

| Pole | Hodnota |
|---|---|
| Request method | `POST` |
| Header `Authorization` | `Bearer ` a za mezeru vlož klíč z kroku 1 |
| Header `Accept` | `application/vnd.github+json` |
| Header `Content-Type` | `application/json` |
| Request body | `{"ref":"master"}` |

6. Klikni na **Create** a stejně vytvoř druhou úlohu `Přehled trhu 22:30`
   s výrazem `30 22 * * 1-5`.

## 3. Zkouška

U jedné úlohy spusť **Test run**. Pozor, spustí se skutečný bot: přijde zpráva na
Telegram a běh stojí asi 15 centů.

- Odpověď **2xx** (obvykle 204) znamená, že GitHub požadavek přijal. Běh uvidíš
  v repozitáři v záložce **Actions** s označením *workflow_dispatch*.
- **401:** klíč je špatně zkopírovaný nebo vypršel.
- **403** nebo **404:** klíč nemá právo *Actions: Read and write*, nemá vybraný
  tento repozitář, nebo je překlep v adrese.
- **422:** chyba v *Request body*.

## Změna časů

Časy jsou na třech místech a musí si odpovídat: v úlohách na cron-job.org,
v `schedule_guard.py` (`SLOTS`) a v `.github/workflows/market-summary.yml`, kde
záloha běží o 10 minut později.
