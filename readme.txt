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

1. Row 9 (Screen Capture):
   - Diambil dari subfolder:
     * Screen Capture
     * Screen Capture Android
     * Screen Capture iOS
   - Gambar (.png, .jpg, .jpeg, .gif, .webp) otomatis di-render
     ke ukuran Large (ac:height="400") dan berjejer menyamping
     (inline horizontal) di dalam satu paragraf.

2. Row 10 (Log & Database):
   - Diambil dari subfolder:
     * Database
     * Kafka
     * Log
   - Gambar Database otomatis berukuran Large.
   - File log.txt dan kafka.txt TIDAK di-upload sebagai attachment,
     melainkan isinya dibaca dan di-paste langsung sebagai blok teks
     di dalam expand Log / Kafka.

3. Fitur Pengecekan (Idempotent):
   - Sebelum upload, aplikasi membandingkan isi lokal vs isi di Confluence.
   - Jika sudah sama persis, TC tersebut akan otomatis di-SKIP.
   - Hanya TC yang belum ada / berbeda yang akan di-update.


------------------------------------------------------------
2. PANDUAN PENGGUNAAN
------------------------------------------------------------
Langkah-langkah menjalankan aplikasi:

1. Klik 2x file:
   dist\Automation Upload Evidence.exe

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

