============================================================
          AUTOMATION UPLOAD SCENARIO & EVIDENCE v3
============================================================

Aplikasi CLI untuk mengotomatisasi:
1. Upload & Update Scenario Test Case dari file Excel (.xlsx) lokal ke
   tabel Confluence (Row 1 s/d Row 7, Kolom 2).
2. Upload Testing Evidence dari folder lokal (TCxxx) ke halaman Confluence
   serta menata tampilan Expand Macro pada tabel Confluence (Row 9 & Row 10).


------------------------------------------------------------
1. OVERVIEW FITUR V3 (SCENARIO & EVIDENCE)
------------------------------------------------------------
A. Upload / Update Scenario dari Excel Lokal atau Google Spreadsheet (Row 1 - Row 7, Kolom 2):
   - Tersedia 2 pilihan sumber data:
     1) Dari File Excel Lokal (.xlsx)
     2) Dari Google Spreadsheet (cukup masukkan Link URL Google Spreadsheet
        atau Spreadsheet ID; pastikan akses Share diatur ke 'Anyone with the link')
   - Memilih nama Sheet dari daftar sheet yang ada di Excel / Google Spreadsheet.
   - Menentukan kolom dan rentang row Excel secara fleksibel untuk:
     * Row 1 Kolom 2 : No. Test Case   (contoh: A2-A97)
     * Row 2 Kolom 2 : Function        (contoh: B2-B97, B2, atau B)
     * Row 3 Kolom 2 : Scenario        (contoh: C2-C97 atau C)
     * Row 4 Kolom 2 : Pre Condition   (contoh: D2-D97 atau D)
     * Row 5 Kolom 2 : Input Data      (contoh: E2-E97 atau E)
     * Row 6 Kolom 2 : Steps           (contoh: F2-F97 atau F)
     * Row 7 Kolom 2 : Expected Result (contoh: G2-G97 atau G)
   - Jika tabel TC sudah ada di Confluence, aplikasi meng-update isi
     Row 1 s/d Row 7 Kolom 2 (tanpa merusak evidence di Row 9 & 10).
   - Jika tabel TC belum ada di Confluence, aplikasi otomatis membuatkan
     tabel TC baru sesuai format halaman.

B. Upload Evidence dari Folder Lokal (Row 9 & Row 10):
   1. Row 9 (Screen Capture & Folder Lainnya):
      - Diambil dari subfolder:
        * Screen Capture
        * Screen Capture Android
        * Screen Capture iOS
        * Folder lainnya dengan nama apa pun (misal: Test, CORE, PIS, NDS, dll.)
      - Gambar (.png, .jpg, .jpeg, .gif, .webp) otomatis di-upload sebagai
        attachment dan di-render ke ukuran Large (ac:height="400") berjejer menyamping.
      - File teks (.txt) otomatis di-render sebagai blok teks inline di dalam expand.

   2. Row 10 (Log & Database):
      - Diambil dari subfolder:
        * Database
        * Kafka
        * Log
      - Gambar Database otomatis berukuran Large sebagai attachment.
      - File teks (.txt seperti log.txt, kafka.txt) otomatis di-render sebagai
        blok teks inline di dalam expand Log / Kafka (tidak di-upload sebagai attachment).

C. Fitur Pengecekan (Idempotent) & Batching Otomatis:
   - Sebelum upload, aplikasi membandingkan isi lokal/Excel vs isi di Confluence.
   - Jika sudah sama persis, TC tersebut akan otomatis di-SKIP.
   - Saat memilih 'all' atau banyak TC, proses dibagi dalam batch (5 TC/batch)
     dan disimpan bertahap ke Confluence dilengkapi auto-retry.


------------------------------------------------------------
2. PANDUAN PENGGUNAAN
------------------------------------------------------------
Langkah-langkah menjalankan aplikasi:

1. Klik 2x file:
   run.bat
   (Otomatis mendeteksi atau memasang Python jika belum terpasang)

2. Masukkan Kredensial Confluence:
   - Masukkan Page ID: 2273465619
   - Masukkan Personal Token: <token_personal_access_token_anda>

3. Pilih Menu Utama:
   1. Upload / Update Scenario (dari Excel -> Row 1 s/d Row 7)
   2. Upload Evidence (dari Folder Lokal -> Row 9 & Row 10)
   3. Ubah Kredensial (Page ID / Personal Token)
   4. Keluar (Exit)

4. Pilih Test Case yang ingin diproses:
   - TC001        : Proses 1 TC tertentu
   - TC001,TC005  : Proses beberapa TC sekaligus
   - TC001-TC005  : Proses seluruh TC dalam rentang
   - all          : Proses semua TC
   - setting/path : Ubah pengaturan Excel/Sheet/Kolom atau Path Folder
   - menu         : Kembali ke Menu Utama (Scenario / Evidence)
   - home         : Kembali ke pengaturan Page ID & Token
   - exit         : Menutup aplikasi


------------------------------------------------------------
3. TIPS & TROUBLESHOOTING
------------------------------------------------------------
- Pastikan tab browser halaman Confluence tidak sedang dalam mode 'Edit'
  (Draft) saat script dijalankan, agar perubahan tidak tertimpa draft lama.
- Nama file attachment antar-TC otomatis diberi prefix TCxxx_ agar gambar
  dengan nama serupa tidak saling menimpa di halaman Confluence.
============================================================

