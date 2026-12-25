# CIPHER Suite — مجموعة أدوات المطبعة والتصميم

الإصدار الحالي: **`v1.0.15`** — جميع التطبيقات والإضافات مرتبطة بـ **تحديث تلقائي مباشر من GitHub** (بدون الحاجة لإعادة التحميل اليدوي بعد التثبيت الأول).

---

## 1) تطبيقات سطح المكتب (Windows)

> جميع حزم التثبيت **خالية من أي ملف EXE غير موقّع** (تعمل بمحرك Python الموقّع رسمياً من Python Software Foundation) لتجنب الحذف الخاطئ من Windows Defender.

| التطبيق | الوصف | التحميل (التثبيت الأول) |
|---|---|---|
| **CIPHER PDF Studio** | قارئ ومونتاج الـ PDF الاحترافي والطباعة السريعة (كتيّبات، شيتات، مزامنة كانون وريكو، سحب وإفلات الصور) | [تحميل `CIPHER_PDF_Studio.zip`](https://github.com/kmoayad99-a11y/CIPHER-Suite/releases/latest/download/CIPHER_PDF_Studio.zip) |
| **CIPHER Print** | الطباعة الجماعية السريعة (PDF، Word، Excel، PowerPoint، صور) بأمر موحّد ومعاينة وتدوير مستقل وتصفير تلقائي للكانون | [تحميل `CIPHER_Print.zip`](https://github.com/kmoayad99-a11y/CIPHER-Suite/releases/latest/download/CIPHER_Print.zip) |
| **CIPHER Drop** | رف عائم بالسحب والإفلات لتحويل وضغط ودمج الملفات بسرعة | [تحميل `CIPHER_Drop.zip`](https://github.com/kmoayad99-a11y/CIPHER-Suite/releases/latest/download/CIPHER_Drop.zip) |

### طريقة التثبيت (مرة واحدة فقط)
1. حمّل الملف المضغوط (`.zip`) المطلوب من الجدول أعلاه.
2. فك الضغط بالكامل (**Extract All**).
3. شغّل ملف **`Install_*.cmd`** — سينسخ التطبيق إلى `%LOCALAPPDATA%\CIPHER` وينشئ اختصاراً على سطح المكتب وقائمة ابدأ.

---

## 2) إضافات Adobe Illustrator (CEP Plugins)

| الإضافة | الوصف | المجلد |
|---|---|---|
| **CIPHER Print Tools** | أدوات تجهيز الطباعة والمونتاج داخل Adobe Illustrator | [`plugins/Illustrator_Print_Tools`](plugins/Illustrator_Print_Tools) |
| **CIPHER QR & Barcode** | توليد رموز QR وباركود فيكتور مباشرة داخل Adobe Illustrator | [`plugins/Illustrator_Vector_QR_Barcode`](plugins/Illustrator_Vector_QR_Barcode) |
| **CIPHER Bulk Names** | تبديل وتوليد الأسماء الجماعي للشهادات والبطاقات بضغطة زر | [`plugins/Illustrator_Easy_BulkNames`](plugins/Illustrator_Easy_BulkNames) |
| **CIPHER Photo Fix** | تحسين ومعالجة صور واتساب تلقائياً لتصبح جاهزة للطباعة | [`plugins/Illustrator_WhatsApp_PhotoFix`](plugins/Illustrator_WhatsApp_PhotoFix) |

### تحميل وتثبيت جميع الإضافات بضغطة واحدة
1. حمّل [**`CIPHER_Illustrator_Plugins.zip`**](https://github.com/kmoayad99-a11y/CIPHER-Suite/releases/latest/download/CIPHER_Illustrator_Plugins.zip).
2. فك الضغط وشغّل **`Install_All_CIPHER_Plugins.cmd`**.
3. أعد تشغيل Adobe Illustrator وافتح الإضافات من: `Window > Extensions (legacy)`.

---

## 3) كيف يعمل التحديث التلقائي؟

- **في تطبيقات سطح المكتب (PDF Studio / Print / Drop):**
  - عند فتح التطبيق، يتحقق تلقائياً في الخلفية من ملف `manifest.json` على GitHub.
  - عند وجود إصدار جديد، يحمّل التحديث الصغير فقط (يتحقق من بصمة `SHA-256`) ويعرض رسالة لتثبيته وإعادة فتح التطبيق فوراً (أو يطبّقه تلقائياً في الفتحة التالية).
  - يعمل بدون إنترنت بسلاسة (يتجاهل الفحص بصمت).
- **في إضافات Adobe Illustrator:**
  - عند فتح أي إضافة داخل إليستريتور، تتحقق تلقائياً في الخلفية من `manifest.json`.
  - عند وجود إصدار جديد، تحمّله وتتحقق من `SHA-256` وتحدّث ملفاتها تلقائياً ثم تعرض شريطاً أخضر أعلى الإضافة مع زر **«إعادة تحميل»** (بدون الحاجة لإغلاق إليستريتور).

---

## 4) نشر تحديث جديد (للمطوّر)

```powershell
# نشر تحديث كود سريع (ينزل تلقائياً لجميع الأجهزة خلال ثوانٍ)
python publish_release.py --version 1.0.1

# نشر تحديث + إعادة بناء حزم التثبيت الكاملة على سطح المكتب وGitHub Releases
python publish_release.py --version 1.0.1 --full-installers
```
