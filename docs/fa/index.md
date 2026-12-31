---
title: "YazSes — فارسی"
description: "YazSes ابزاری رایگان و متن‌باز برای تایپ صوتی در Linux، macOS و Windows است. کلید میانبر را نگه دارید، صحبت کنید و رها کنید؛ متن در برنامهٔ فعال وارد می‌شود. تشخیص گفتار به‌طور پیش‌فرض روی رایانهٔ خودتان انجام می‌شود و صدا و متن از دستگاه خارج نمی‌شوند. استفاده از آن به حساب کاربری، اشتراک یا کلید API نیاز ندارد. مجوز نرم‌افزار Apache 2.0 است."
alternates:
  en: index.md
---

**Read this in other languages:** [English](../index.md) · [Deutsch](../de/index.md) · [Nederlands](../nl/index.md) · [Tiếng Việt](../vi/index.md) · [Türkçe](../tr/index.md) · [bahasa Indonesia](../id/index.md) · [español](../es/index.md) · [français](../fr/index.md) · [italiano](../it/index.md) · [polski](../pl/index.md) · [português do Brasil](../pt-BR/index.md) · [svenska](../sv/index.md) · [čeština](../cs/index.md) · [ελληνικά](../el/index.md) · [Русский](../ru/index.md) · [українська](../uk/index.md) · [اردو](../ur/index.md) · [العربية](../ar/index.md) · فارسی · [हिंदी](../hi/index.md) · [বাংলা](../bn/index.md) · [தமிழ்](../ta/index.md) · [తెలుగు](../te/index.md) · [ไทย](../th/index.md) · [日本語](../ja/index.md) · [简体中文](../zh-CN/index.md) · [繁體中文](../zh-TW/index.md) · [한국어](../ko/index.md)

<div dir="rtl" markdown="1">

<!-- yazses-l10n: locale=fa; source=README.md; source_sha=3baacb8; scope=partial; status=active; reviewer=@matinkalanigha-pixel -->


# YazSes

YazSes ابزاری رایگان و متن‌باز برای تایپ صوتی در Linux، macOS و Windows است. کلید میانبر را نگه دارید، صحبت کنید و رها کنید؛ متن در همان برنامه‌ای که با آن کار می‌کنید وارد می‌شود. تشخیص گفتار روی رایانهٔ خودتان انجام می‌شود و به‌طور پیش‌فرض، صدا و متن از دستگاه خارج نمی‌شوند. برای استفاده به حساب کاربری، اشتراک یا کلید API نیازی نیست. این نرم‌افزار با مجوز Apache 2.0 منتشر می‌شود.

## چه کاری انجام می‌دهد

- 🎙️ **تایپ صوتی** — کلید میانبر را نگه دارید، صحبت کنید و رها کنید. متن در پنجرهٔ فعالی که با آن کار می‌کنید، مانند ایمیل، مرورگر، چت، ویرایشگر یا ترمینال، وارد می‌شود.

- 🗣️ **فرمان‌های صوتی** — عبارت‌هایی مانند `scratch that`، `new line` یا `go to line 42` را بگویید تا YazSes فرمان مربوط را اجرا کند ، نه اینکه کلمات را به‌صورت متن تایپ کند.

- 📄 **تبدیل فایل‌های ضبط‌ شده به متن** — دستور `yazses transcribe interview.m4a` یک فایل صوتی یا ویدیویی را به متن تبدیل می‌کند. در صورت فعال بودن قابلیت مربوط، مشخص می‌شود هر بخش از متن را چه کسی گفته است.

- 👥 **یادداشت‌برداری از جلسات** — با اجرای دستور `yazses meeting start` ضبط جلسه آغاز می‌شود و با اجرای `yazses meeting stop` پایان می‌یابد. YazSes متن جلسه را همراه با مشخص‌کردن گویندهٔ هر بخش تولید می‌کند. همچنین می‌توانید به‌صورت اختیاری با کمک یک مدل هوش مصنوعی محلی، صورت‌جلسه تهیه کنید.

- 🔒 **حریم خصوصی به‌طور پیش‌فرض** — پردازش گفتار روی CPU رایانهٔ خودتان انجام می‌شود. به‌طور پیش‌فرض، هیچ فایل صوتی یا متن تبدیل‌شده‌ای از دستگاه شما خارج نمی‌شود.

**قابلیت‌های دیگر:** ماکروهای صوتی چندمرحله‌ای و واژگان سفارشی برای اصلاح کلماتی که اشتباه تشخیص داده می‌شوند؛ حالت سازگار با گفتار ناروان که لکنت‌ها و تکرارها را یکپارچه می‌کند (`b-b-because` ← `because`)؛ یادگیری اختیاری و رمزگذاری‌شده روی دستگاه که با استفاده از اصلاحات خودتان پیشنهادهایی برای افزایش دقت ارائه می‌دهد؛ پیمایش در ویرایشگر با استفاده از LSP و اتصال Neovim (اختیاری)؛ کالیبراسیون میکروفون برای دسترس‌پذیری؛ محرک آزمایشی EMG (حسگر عضلانی) که به‌طور پیش‌فرض غیرفعال است؛ و پوشش اختیاری نمایش فعالیت صوتی در نزدیکی مکان‌نما.

[فهرست قابلیت‌ها](https://github.com/MSKazemi/yazses/blob/main/docs/features.md) جزئیات تمام قابلیت‌ها و روش فعال‌سازی آن‌ها را توضیح می‌دهد.

> **قابلیت‌های اختیاری:** تایپ صوتی بدون نیاز به نصب افزونه کار می‌کند. برای نمایش برچسب گویندگان، افزونهٔ `pipx install 'yazses[diarization]'` لازم است که مدل‌هایی با حجم تقریبی ۴۵ مگابایت را یک‌بار دانلود می‌کند. تهیهٔ صورت‌جلسه نیز به افزونهٔ `notes` و یک مدل محلی GGUF که باید خودتان فراهم کنید نیاز دارد. هر دو قابلیت به‌طور پیش‌فرض غیرفعال هستند. [جزئیات یادداشت‌برداری آفلاین جلسات](https://github.com/MSKazemi/yazses/blob/main/docs/meeting-notes-offline.md).

## نصب

سیستم‌عامل خود را انتخاب کنید. هر روش نصب با یک دستور آغاز می‌شود و پس از آن، تنظیم اولیهٔ کوتاهی لازم دارد.

**🐧 Linux** (بیشترین تعداد گزارش‌های آزمایش روی دستگاه‌های واقعی مربوط به Linux است)

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/MSKazemi/yazses/main/install.sh)
```

پس از نصب، یک‌بار از حساب کاربری خود خارج شوید و دوباره وارد شوید تا YazSes به صفحه‌کلید دسترسی پیدا کند. سپس دستور `yazses start` را اجرا کنید.

[راهنمای کامل نصب Linux](https://mskazemi.com/yazses/install-linux.html)

**🍎 macOS، پردازنده‌های Apple silicon (M1 یا جدیدتر)** (نسخهٔ آزمایشی)

```bash
brew tap MSKazemi/yazses && brew trust MSKazemi/yazses && brew install --cask yazses
```

پس از نصب، YazSes را از پوشهٔ Applications اجرا کنید. ازآنجاکه برنامه هنوز امضای دیجیتال ندارد، macOS ممکن است در نخستین اجرا مانع بازشدن آن شود. در این صورت، در مسیر System Settings → Privacy & Security گزینهٔ Open Anyway را انتخاب کنید و در صورت درخواست، دسترسی‌های Microphone، Accessibility و Input Monitoring را فعال کنید.

اگر Mac شما پردازندهٔ Intel دارد، به‌جای Homebrew فایل `-macos-x86_64.dmg` را از [صفحهٔ انتشارها](https://github.com/MSKazemi/yazses/releases/latest) دریافت کنید.

در نسخه‌های منتشرشده پس از 2.43.2، نصب از طریق Homebrew دستور `yazses` را به PATH اضافه می‌کند. در صورت استفاده از فایل `.dmg` یا نسخهٔ 2.43.2، رابط خط فرمان را با مسیر زیر اجرا کنید:

```bash
/Applications/YazSes.app/Contents/MacOS/YazSes --cli doctor
```

[راهنمای کامل نصب macOS](https://mskazemi.com/yazses/macos-install.html)

**🪟 Windows** (نسخهٔ آزمایشی)

```powershell
winget install MSKazemi.YazSes
```
ممکن است نسخهٔ موجود در winget با کمی تأخیر نسبت به آخرین انتشار به‌روزرسانی شود. نصب‌کنندهٔ مستقیم را می‌توانید از [صفحهٔ انتشارها](https://github.com/MSKazemi/yazses/releases/latest) دریافت کنید. Scoop و Chocolatey نیز نسخه‌های منتشرشده را دنبال می‌کنند.

[راهنمای کامل نصب Windows](https://mskazemi.com/yazses/windows-install.html)

### شروع صحبت

کلید میانبر را نگه دارید، صحبت کنید و رها کنید. متن در برنامهٔ فعالی که با آن کار می‌کنید وارد می‌شود.

کلیدهای میانبر پیش‌فرض:

| سیستم‌عامل | کلید میانبر |
|---|---|
| Linux | `Right Alt` |
| macOS | `Right Option` |
| Windows | `Right Ctrl` |

برای تغییر کلید میانبر از دستور `yazses hotkey set <key>` استفاده کنید.

اگر برنامه واکنشی نشان نداد، دستور `yazses doctor` را اجرا کنید. این دستور میکروفون، کلید میانبر و عملکرد تایپ را بررسی می‌کند و مشکلات احتمالی را گزارش می‌دهد.

> **توجه:** نسخه‌های macOS و Windows هنوز آزمایشی هستند. Linux بیشترین گزارش  از دستگاه‌های واقعی را دارد. نسخه‌های macOS و Windows جدیدتر هستند و [جدول اعتبارسنجی](https://github.com/MSKazemi/yazses/blob/main/docs/validation-matrix.md) مشخص می‌کند کدام بخش‌ها روی سخت‌افزار واقعی آزمایش شده‌اند. اگر از این نسخه‌ها استفاده کردید، گزارش کوتاهی از تجربهٔ خود ارائه دهید؛ این یکی از مشارکت‌های ارزشمند شماست.

**هنوز آمادهٔ نصب نیستید؟** با استفاده از `uvx yazses transcribe <file>` می‌توانید بدون نصب مستقیم برنامه، یک فایل را به متن تبدیل کنید. همچنین می‌توانید [بدون نصب برنامه آن را امتحان کنید](https://mskazemi.com/yazses/try-without-installing.html)؛ از طریق Docker یا مرورگر. پیش از نصب نیز می‌توانید [هزینه‌ها و پیش‌نیازهای نصب](https://mskazemi.com/yazses/install-cost.html) را بررسی کنید. روش‌های APT، Snap، pipx، فایل `.dmg` و `.exe` نیز در [راهنمای همهٔ روش‌های نصب](https://github.com/MSKazemi/yazses#all-install-options) توضیح داده شده‌اند.

> **دربارهٔ Hugging Face:** دموی آنلاین [Hugging Face](https://huggingface.co/spaces/mskazemi/yazses-offline-transcription-demo) صفحه‌ای جداگانه است که فایل صوتی را روی سرورهای Hugging Face پردازش می‌کند؛ بنابراین برای بررسی دقت مناسب است، نه برای استفاده از فایل‌های صوتی خصوصی. GitHub همچنان محل اصلی نگهداری کد و مشارکت‌های پروژه است. سازمان این پروژه در [huggingface.co/yazses](https://huggingface.co/yazses) قرار دارد. [جزئیات بیشتر](https://github.com/MSKazemi/yazses/blob/main/docs/hugging-face.md).

## حریم خصوصی

به‌طور پیش‌فرض، تبدیل گفتار به متن روی رایانهٔ خودتان انجام می‌شود؛ در این فرایند، صدای شما یا متن حاصل از آن از دستگاه خارج نمی‌شود. برنامه تله‌متری ندارد و برای پردازش گفتار به سرویس ابری وابسته نیست.

## بیشتر

بقیهٔ مستندات فعلاً به انگلیسی هستند.

- [مستندات کامل](https://mskazemi.com/yazses/)
- [README کامل انگلیسی](https://github.com/MSKazemi/yazses#readme)
- [مسائل و پرسش‌ها](https://github.com/MSKazemi/yazses/issues)

---

## Contributors

<!-- ALL-CONTRIBUTORS-LIST:START - Do not remove or modify this section -->
<!-- prettier-ignore-start -->
<!-- markdownlint-disable -->
<table>
  <tbody>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/MSKazemi"><img src="https://avatars.githubusercontent.com/u/13011878?v=4&size=100" width="100px" height="100px" alt="Mohsen Seyedkazemi Ardebili"/><br /><sub><b>Mohsen Seyedkazemi Ardebili</b></sub></a><br /><a href="#maintenance-MSKazemi" title="Maintenance">🚧</a> <a href="https://github.com/MSKazemi/yazses/commits?author=MSKazemi" title="Code">💻</a> <a href="https://github.com/MSKazemi/yazses/commits?author=MSKazemi" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/lntutor"><img src="https://avatars.githubusercontent.com/u/1948922?v=4&size=100" width="100px" height="100px" alt="lntutor"/><br /><sub><b>lntutor</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=lntutor" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/HeaTTap"><img src="https://avatars.githubusercontent.com/u/83951176?v=4&size=100" width="100px" height="100px" alt="HeaTTap"/><br /><sub><b>HeaTTap</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=HeaTTap" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/jackie-cqz"><img src="https://avatars.githubusercontent.com/u/88996311?v=4&size=100" width="100px" height="100px" alt="jackie-cqz"/><br /><sub><b>jackie-cqz</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=jackie-cqz" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Parinitha-26"><img src="https://avatars.githubusercontent.com/u/199358281?v=4&size=100" width="100px" height="100px" alt="Parinitha-26"/><br /><sub><b>Parinitha-26</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=Parinitha-26" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Ash-Isha"><img src="https://avatars.githubusercontent.com/u/192003854?v=4&size=100" width="100px" height="100px" alt="Ash-Isha"/><br /><sub><b>Ash-Isha</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=Ash-Isha" title="Code">💻</a> <a href="https://github.com/MSKazemi/yazses/commits?author=Ash-Isha" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Maqbool61"><img src="https://avatars.githubusercontent.com/u/68494045?v=4&size=100" width="100px" height="100px" alt="Maqbool Ahmed"/><br /><sub><b>Maqbool Ahmed</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=Maqbool61" title="Code">💻</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/MSKazemi/yazses/commits?author=waterlemonnn"><img src="https://avatars.githubusercontent.com/u/145488564?v=4&size=100" width="100px" height="100px" alt="Renji"/><br /><sub><b>Renji</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=waterlemonnn" title="Code">💻</a> <a href="https://github.com/MSKazemi/yazses/commits?author=waterlemonnn" title="Tests">⚠️</a> <a href="https://github.com/MSKazemi/yazses/commits?author=waterlemonnn" title="Documentation">📖</a> <a href="#security-waterlemonnn" title="Security">🛡️</a> <a href="#infra-waterlemonnn" title="Infrastructure (Hosting, Build-Tools, etc)">🚇</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/slegarraga"><img src="https://avatars.githubusercontent.com/u/64795732?v=4&size=100" width="100px" height="100px" alt="Sebastian Legarraga"/><br /><sub><b>Sebastian Legarraga</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=slegarraga" title="Code">💻</a> <a href="#userTesting-slegarraga" title="User Testing">📓</a> <a href="#platform-slegarraga" title="Packaging/porting to new platform">📦</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/YossiMH"><img src="https://avatars.githubusercontent.com/u/21257793?v=4&size=100" width="100px" height="100px" alt="YossiMH"/><br /><sub><b>YossiMH</b></sub></a><br /><a href="#ideas-YossiMH" title="Ideas, Planning, & Feedback">🤔</a> <a href="https://github.com/MSKazemi/yazses/issues?q=author%3AYossiMH" title="Bug reports">🐛</a> <a href="#research-YossiMH" title="Research">🔬</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Prithvi4904"><img src="https://avatars.githubusercontent.com/u/216231806?v=4&size=100" width="100px" height="100px" alt="Prithvi4904"/><br /><sub><b>Prithvi4904</b></sub></a><br /><a href="#translation-Prithvi4904" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/4nmus"><img src="https://avatars.githubusercontent.com/u/145120721?v=4&size=100" width="100px" height="100px" alt="4nmus"/><br /><sub><b>4nmus</b></sub></a><br /><a href="#translation-4nmus" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Mr-Neutr0n"><img src="https://avatars.githubusercontent.com/u/64578610?v=4&size=100" width="100px" height="100px" alt="hari"/><br /><sub><b>hari</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=Mr-Neutr0n" title="Documentation">📖</a> <a href="#example-Mr-Neutr0n" title="Examples">💡</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/mercael91"><img src="https://avatars.githubusercontent.com/u/257655913?v=4&size=100" width="100px" height="100px" alt="mercael"/><br /><sub><b>mercael</b></sub></a><br /><a href="#infra-mercael91" title="Infrastructure (Hosting, Build-Tools, etc)">🚇</a> <a href="https://github.com/MSKazemi/yazses/commits?author=mercael91" title="Documentation">📖</a> <a href="https://github.com/MSKazemi/yazses/commits?author=mercael91" title="Tests">⚠️</a> <a href="#example-mercael91" title="Examples">💡</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/happytester-funbugs"><img src="https://avatars.githubusercontent.com/u/184687761?v=4&size=100" width="100px" height="100px" alt="Tanya Martin-McClellan"/><br /><sub><b>Tanya Martin-McClellan</b></sub></a><br /><a href="#userTesting-happytester-funbugs" title="User Testing">📓</a> <a href="https://github.com/MSKazemi/yazses/issues?q=author%3Ahappytester-funbugs" title="Bug reports">🐛</a> <a href="#platform-happytester-funbugs" title="Packaging/porting to new platform">📦</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/AtmanActive"><img src="https://avatars.githubusercontent.com/u/7526717?v=4&size=100" width="100px" height="100px" alt="AtmanActive"/><br /><sub><b>AtmanActive</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/issues?q=author%3AAtmanActive" title="Bug reports">🐛</a> <a href="#userTesting-AtmanActive" title="User Testing">📓</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/hoti-code"><img src="https://avatars.githubusercontent.com/u/320443384?v=4&size=100" width="100px" height="100px" alt="hoti-code"/><br /><sub><b>hoti-code</b></sub></a><br /><a href="#userTesting-hoti-code" title="User Testing">📓</a> <a href="https://github.com/MSKazemi/yazses/issues?q=author%3Ahoti-code" title="Bug reports">🐛</a> <a href="#platform-hoti-code" title="Packaging/porting to new platform">📦</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/jayavandhiniMK"><img src="https://avatars.githubusercontent.com/u/221181058?v=4&size=100" width="100px" height="100px" alt="Jayavandhini M K"/><br /><sub><b>Jayavandhini M K</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=jayavandhiniMK" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/visheshbpatel"><img src="https://avatars.githubusercontent.com/u/206997413?v=4&size=100" width="100px" height="100px" alt="Vishesh Patel"/><br /><sub><b>Vishesh Patel</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=visheshbpatel" title="Documentation">📖</a> <a href="#userTesting-visheshbpatel" title="User Testing">📓</a> <a href="https://github.com/MSKazemi/yazses/issues?q=author%3Avisheshbpatel" title="Bug reports">🐛</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/fall-water-zxc"><img src="https://avatars.githubusercontent.com/u/210990993?v=4&size=100" width="100px" height="100px" alt="fall-water-zxc"/><br /><sub><b>fall-water-zxc</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=fall-water-zxc" title="Documentation">📖</a> <a href="#userTesting-fall-water-zxc" title="User Testing">📓</a> <a href="https://github.com/MSKazemi/yazses/issues?q=author%3Afall-water-zxc" title="Bug reports">🐛</a> <a href="#platform-fall-water-zxc" title="Packaging/porting to new platform">📦</a> <a href="#example-fall-water-zxc" title="Examples">💡</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/greatlord"><img src="https://avatars.githubusercontent.com/u/2506501?v=4&size=100" width="100px" height="100px" alt="Magnus Olsen"/><br /><sub><b>Magnus Olsen</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/issues?q=author%3Agreatlord" title="Bug reports">🐛</a> <a href="#ideas-greatlord" title="Ideas, Planning, & Feedback">🤔</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Akgithub2028"><img src="https://avatars.githubusercontent.com/u/181275449?v=4&size=100" width="100px" height="100px" alt="Aayaann Kausar"/><br /><sub><b>Aayaann Kausar</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=Akgithub2028" title="Documentation">📖</a> <a href="#userTesting-Akgithub2028" title="User Testing">📓</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/auroraxo"><img src="https://avatars.githubusercontent.com/u/325296939?v=4&size=100" width="100px" height="100px" alt="Aurora"/><br /><sub><b>Aurora</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=auroraxo" title="Code">💻</a> <a href="https://github.com/MSKazemi/yazses/commits?author=auroraxo" title="Tests">⚠️</a> <a href="#platform-auroraxo" title="Packaging/porting to new platform">📦</a> <a href="#research-auroraxo" title="Research">🔬</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/MSKazemi/yazses/commits?author=YuuGR1337"><img src="https://avatars.githubusercontent.com/u/241930202?v=4&size=100" width="100px" height="100px" alt="Elkero"/><br /><sub><b>Elkero</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=YuuGR1337" title="Documentation">📖</a> <a href="#translation-YuuGR1337" title="Translation">🌍</a> <a href="https://github.com/MSKazemi/yazses/issues?q=author%3AYuuGR1337" title="Bug reports">🐛</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Guruharishb"><img src="https://avatars.githubusercontent.com/u/170197232?v=4&size=100" width="100px" height="100px" alt="Guruharishb"/><br /><sub><b>Guruharishb</b></sub></a><br /><a href="#translation-Guruharishb" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://x.com/WEFramework"><img src="https://avatars.githubusercontent.com/u/248577390?v=4&size=100" width="100px" height="100px" alt="DeliberateEnsemble"/><br /><sub><b>DeliberateEnsemble</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=vortsghost2025" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/doeil1614-ops"><img src="https://avatars.githubusercontent.com/u/298136347?v=4&size=100" width="100px" height="100px" alt="doeil1614-ops"/><br /><sub><b>doeil1614-ops</b></sub></a><br /><a href="#translation-doeil1614-ops" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/musabustun"><img src="https://avatars.githubusercontent.com/u/59414375?v=4&size=100" width="100px" height="100px" alt="Musab Yusuf Üstün"/><br /><sub><b>Musab Yusuf Üstün</b></sub></a><br /><a href="#translation-musabustun" title="Translation">🌍</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/sameer8945"><img src="https://avatars.githubusercontent.com/u/224630461?v=4&size=100" width="100px" height="100px" alt="sameer"/><br /><sub><b>sameer</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=sameer8945" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/MSKazemi/yazses/commits?author=HarshRajSinghania"><img src="https://avatars.githubusercontent.com/u/40535627?v=4&size=100" width="100px" height="100px" alt="Harsh Raj Singhania"/><br /><sub><b>Harsh Raj Singhania</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=HarshRajSinghania" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/laurash96"><img src="https://avatars.githubusercontent.com/u/49080366?v=4&size=100" width="100px" height="100px" alt="Laura Saldarriaga Higuita"/><br /><sub><b>Laura Saldarriaga Higuita</b></sub></a><br /><a href="#translation-laurash96" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Tiyatrotist"><img src="https://avatars.githubusercontent.com/u/179411334?v=4&size=100" width="100px" height="100px" alt="Tiyatrotist"/><br /><sub><b>Tiyatrotist</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=Tiyatrotist" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/AmothissacrajT"><img src="https://avatars.githubusercontent.com/u/202615530?v=4&size=100" width="100px" height="100px" alt="Amoth issac raj"/><br /><sub><b>Amoth issac raj</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=AmothissacrajT" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Adharsh75r"><img src="https://avatars.githubusercontent.com/u/202615849?v=4&size=100" width="100px" height="100px" alt="Adharsh Narayan"/><br /><sub><b>Adharsh Narayan</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=Adharsh75r" title="Documentation">📖</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/LE-VAI"><img src="https://avatars.githubusercontent.com/u/281449961?v=4&size=100" width="100px" height="100px" alt="LE-VAI"/><br /><sub><b>LE-VAI</b></sub></a><br /><a href="#ideas-LE-VAI" title="Ideas, Planning, & Feedback">🤔</a> <a href="#research-LE-VAI" title="Research">🔬</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/yangjie-AE"><img src="https://avatars.githubusercontent.com/u/316910424?v=4&size=100" width="100px" height="100px" alt="yangjie-AE"/><br /><sub><b>yangjie-AE</b></sub></a><br /><a href="#translation-yangjie-AE" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/VatsalRaina01"><img src="https://avatars.githubusercontent.com/u/154910553?v=4&size=100" width="100px" height="100px" alt="Vatsal Raina"/><br /><sub><b>Vatsal Raina</b></sub></a><br /><a href="#example-VatsalRaina01" title="Examples">💡</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/sahanaekin7-crypto"><img src="https://avatars.githubusercontent.com/u/256977437?v=4&size=100" width="100px" height="100px" alt="sahanaekin7-crypto"/><br /><sub><b>sahanaekin7-crypto</b></sub></a><br /><a href="#translation-sahanaekin7-crypto" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/MarekMnahoncak"><img src="https://avatars.githubusercontent.com/u/195477076?v=4&size=100" width="100px" height="100px" alt="MarekMnahoncak"/><br /><sub><b>MarekMnahoncak</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=MarekMnahoncak" title="Code">💻</a> <a href="https://github.com/MSKazemi/yazses/commits?author=MarekMnahoncak" title="Tests">⚠️</a> <a href="#infra-MarekMnahoncak" title="Infrastructure (Hosting, Build-Tools, etc)">🚇</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/mrCabez"><img src="https://avatars.githubusercontent.com/u/110625817?v=4&size=100" width="100px" height="100px" alt="mrCabez"/><br /><sub><b>mrCabez</b></sub></a><br /><a href="#translation-mrCabez" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/shashiharanramvanam-crypto"><img src="https://avatars.githubusercontent.com/u/226146568?v=4&size=100" width="100px" height="100px" alt="Vanam Shashi Haran Ram"/><br /><sub><b>Vanam Shashi Haran Ram</b></sub></a><br /><a href="#translation-shashiharanramvanam-crypto" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/filip-dzivy"><img src="https://avatars.githubusercontent.com/u/206750379?v=4&size=100" width="100px" height="100px" alt="filip-dzivy"/><br /><sub><b>filip-dzivy</b></sub></a><br /><a href="#infra-filip-dzivy" title="Infrastructure (Hosting, Build-Tools, etc)">🚇</a> <a href="https://github.com/MSKazemi/yazses/commits?author=filip-dzivy" title="Tests">⚠️</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/yoreva-01"><img src="https://avatars.githubusercontent.com/u/195282707?v=4&size=100" width="100px" height="100px" alt="Yusuf Orçan"/><br /><sub><b>Yusuf Orçan</b></sub></a><br /><a href="#data-yoreva-01" title="Data">🔣</a> <a href="https://github.com/MSKazemi/yazses/commits?author=yoreva-01" title="Tests">⚠️</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Warayuth014"><img src="https://avatars.githubusercontent.com/u/124881432?v=4&size=100" width="100px" height="100px" alt="Warayut Bunbanlu"/><br /><sub><b>Warayut Bunbanlu</b></sub></a><br /><a href="#translation-Warayuth014" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/nuthakkikeerthi"><img src="https://avatars.githubusercontent.com/u/203968755?v=4&size=100" width="100px" height="100px" alt="nuthakkikeerthi"/><br /><sub><b>nuthakkikeerthi</b></sub></a><br /><a href="#translation-nuthakkikeerthi" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/loneicewolf"><img src="https://avatars.githubusercontent.com/u/68499986?v=4&size=100" width="100px" height="100px" alt="loneicewolf"/><br /><sub><b>loneicewolf</b></sub></a><br /><a href="#translation-loneicewolf" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/2D00M6"><img src="https://avatars.githubusercontent.com/u/196942467?v=4&size=100" width="100px" height="100px" alt="2D00M6"/><br /><sub><b>2D00M6</b></sub></a><br /><a href="#translation-2D00M6" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/Ptraaah"><img src="https://avatars.githubusercontent.com/u/122882415?v=4&size=100" width="100px" height="100px" alt="Ptraaah"/><br /><sub><b>Ptraaah</b></sub></a><br /><a href="#translation-Ptraaah" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/bhuvanvkunte-ux"><img src="https://avatars.githubusercontent.com/u/240848238?v=4&size=100" width="100px" height="100px" alt="bhuvanvkunte-ux"/><br /><sub><b>bhuvanvkunte-ux</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=bhuvanvkunte-ux" title="Documentation">📖</a> <a href="#userTesting-bhuvanvkunte-ux" title="User Testing">📓</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/alphan3231"><img src="https://avatars.githubusercontent.com/u/72256566?v=4&size=100" width="100px" height="100px" alt="Alphan Özcan"/><br /><sub><b>Alphan Özcan</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=alphan3231" title="Tests">⚠️</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/bferanmi806-sketch"><img src="https://avatars.githubusercontent.com/u/277080233?v=4&size=100" width="100px" height="100px" alt="Enoch"/><br /><sub><b>Enoch</b></sub></a><br /><a href="https://github.com/MSKazemi/yazses/commits?author=bferanmi806-sketch" title="Code">💻</a> <a href="https://github.com/MSKazemi/yazses/commits?author=bferanmi806-sketch" title="Tests">⚠️</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/yama5869"><img src="https://avatars.githubusercontent.com/u/110462916?v=4&size=100" width="100px" height="100px" alt="yama5869"/><br /><sub><b>yama5869</b></sub></a><br /><a href="#translation-yama5869" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/matinkalanigha-pixel"><img src="https://avatars.githubusercontent.com/u/227975923?v=4&size=100" width="100px" height="100px" alt="matinkalanigha-pixel"/><br /><sub><b>matinkalanigha-pixel</b></sub></a><br /><a href="#translation-matinkalanigha-pixel" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/vithursika"><img src="https://avatars.githubusercontent.com/u/189144099?v=4&size=100" width="100px" height="100px" alt="Vithursika Vinasiththamby"/><br /><sub><b>Vithursika Vinasiththamby</b></sub></a><br /><a href="#translation-vithursika" title="Translation">🌍</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/codeman101"><img src="https://avatars.githubusercontent.com/u/16909824?v=4&size=100" width="100px" height="100px" alt="Frank Greico"/><br /><sub><b>Frank Greico</b></sub></a><br /><a href="#research-codeman101" title="Research">🔬</a></td>
    </tr>
  </tbody>
</table>

<!-- markdownlint-restore -->
<!-- prettier-ignore-end -->

<!-- ALL-CONTRIBUTORS-LIST:END -->

</div>
