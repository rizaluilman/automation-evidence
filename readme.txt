============================================================
                AUTOMATION UPLOAD EVIDENCE
============================================================

Aplikasi CLI mandiri (Standalone Windows Executable) untuk mengotomatisasi
upload testing evidence dari folder lokal (TCxxx) ke halaman Confluence,
serta menata tampilan Expand Macro pada tabel Confluence (Row 9 & Row 10).

Aplikasi ini TIDAK MEMERLUKAN instalasi Python di komputer target.
Cukup klik ganda (double-click) file "Automation Upload Evidence.exe".


------------------------------------------------------------
1. OVERVIEW PROSES & PEMETAAN FOLDER
------------------------------------------------------------
Aplikasi membaca folder evidence per Test Case (misal: TC001, TC002, dst.):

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

3. Fitur Pengecekan (Idempotent):
   - Sebelum upload, aplikasi membandingkan isi lokal vs isi di Confluence.
   - Jika sudah sama persis, TC tersebut akan otomatis di-SKIP.
   - Hanya TC yang belum ada / berbeda yang akan di-update.


4. Batching Otomatis & Auto-Retry:
   - Saat memilih 'all' atau banyak TC, proses dibagi dalam batch (5 TC/batch).
   - Setiap batch selesai, progress langsung disimpan ke Confluence.
   - Menggunakan jeda (pacing delay) dan auto-retry agar koneksi stabil dan
     tidak terputus oleh firewall/proxy jaringan (WinError 10054).
   - Attachment yang sudah ada dengan ukuran identik otomatis dilewati.


------------------------------------------------------------
2. PANDUAN PENGGUNAAN
------------------------------------------------------------
Langkah-langkah menjalankan aplikasi:

1. Klik 2x file:
   run.bat
   (Otomatis mendeteksi atau memasang Python jika belum terpasang)

2. Masukkan Page ID Confluence:
   Masukkan Page ID: 2273465619
   (Page ID dapat dilihat dari URL Confluence Anda)

3. Masukkan Personal Token Confluence:
   Masukkan Personal Token: <token_personal_access_token_anda>

4. Masukkan Path Evidence:
   Masukkan Path Evidence: C:\path\ke\folder\evidence
   (Path folder yang berisi subfolder TC001, TC002, dst.)

5. Pilih Test Case yang ingin di-upload:
   Aplikasi akan menampilkan daftar TC lokal dan TC yang ada di Confluence.
   Gunakan salah satu format berikut:

   - TC001        : Upload 1 TC tertentu
   - TC001,TC005  : Upload beberapa TC sekaligus
   - TC001-TC005  : Upload seluruh TC dalam rentang
   - all          : Upload semua TC yang ada di folder
   - home         : Kembali ke halaman setup awal (ubah Page ID / Token / Path)
   - exit         : Menutup aplikasi


------------------------------------------------------------
3. TIPS & TROUBLESHOOTING
------------------------------------------------------------
- Pastikan tab browser halaman Confluence tidak sedang dalam mode 'Edit'
  (Draft) saat script dijalankan, agar perubahan tidak tertimpa draft lama.
- Nama file attachment antar-TC otomatis diberi prefix TCxxx_ agar gambar
  dengan nama serupa tidak saling menimpa di halaman Confluence.
============================================================

