# Confluence evidence uploader

CLI untuk meng-upload evidence dari folder `TCxxx` ke attachment Confluence dan mengisi cell terakhir pada row 9 (screen capture) serta row 10 (database, Kafka, log).

## Konfigurasi

Jangan menyimpan token di source code atau commit. Set environment variable berikut pada PowerShell:

```powershell
$env:CONFLUENCE_BASE_URL = "https://confluence.bri.co.id"
$env:CONFLUENCE_PAGE_ID = "22xxxxx"
$env:CONFLUENCE_USERNAME = ""
$env:CONFLUENCE_TOKEN = "<personal-access-token>"
$env:PATH_ROOT_EVIDENCE = "C:\Users\locataion"
```

Untuk Personal Access Token, isi `CONFLUENCE_TOKEN` dengan token saja dan jangan set `CONFLUENCE_USERNAME`; script akan memakai `Authorization: Bearer`. Jika server Anda memakai Basic Auth, gunakan format `username:token` atau set `CONFLUENCE_USERNAME`. Nilai URL pada draft yang dibagikan tidak digunakan sebagai kredensial; gunakan base URL dan page ID.

## Menjalankan

### 1. Mode Aplikasi CLI Interaktif (Rekomendasi)

Cukup jalankan `run.bat` (bisa klik 2x dari File Explorer atau jalankan di PowerShell):

```powershell
cd "C:\Users\location"
.\run.bat
```

Atau langsung menggunakan Python dari `.venv`:

```powershell
cd "C:\Users\location"
.\.venv\Scripts\python.exe .\confluence_evidence.py
```

Saat aplikasi terbuka:
1. Menampilkan judul **Automation Upload Scenario & Evidence v3** dan pesan selamat datang.
2. Meminta input kredensial Confluence:
   ```text
   Masukkan Page ID: 
   Masukkan Personal Token: 
   ```
3. Menampilkan **Menu Utama**:
   ```text
   ============================================================
                            MENU UTAMA                         
   ============================================================
     1. Upload / Update Scenario (dari Excel Lokal / Google Spreadsheet -> Row 1-7)
     2. Upload Evidence (dari Folder Lokal -> Row 9 & Row 10)
     3. Ubah Kredensial (Page ID / Personal Token)
     4. Keluar (Exit)
   ============================================================
   ```
4. **Menu 1 — Upload / Update Scenario (dari Excel Lokal atau Google Spreadsheet)**:
   - Memilih sumber data scenario:
     * **1. Dari File Excel Lokal (`.xlsx`)**: Memasukkan path folder atau file `.xlsx` lokal.
     * **2. Dari Google Spreadsheet (Link URL / Spreadsheet ID)**: Memasukkan link URL Google Spreadsheet (contoh: `https://docs.google.com/spreadsheets/d/.../edit`) atau Spreadsheet ID (pastikan akses *Share* di Google Spreadsheet diatur ke *Anyone with the link* / *Siapa saja yang memiliki link*).
   - Menampilkan daftar Sheet yang tersedia di Excel/Spreadsheet dan memilih nama/nomor Sheet.
   - Menampilkan pratinjau baris awal dari Sheet yang dipilih.
   - Menentukan Kolom & Row Excel untuk masing-masing baris tabel Confluence (Kolom 2):
     * **Row 1 (Kolom 2) — No. Test Case**: contoh `A2-A97`
     * **Row 2 (Kolom 2) — Function**: contoh `B2-B97`, `B2` (jika 1 cell dipakai sama untuk semua TC), atau `B`
     * **Row 3 (Kolom 2) — Scenario**: contoh `C2-C97` atau `C`
     * **Row 4 (Kolom 2) — Pre Condition**: contoh `D2-D97` atau `D`
     * **Row 5 (Kolom 2) — Input Data**: contoh `E2-E97` atau `E`
     * **Row 6 (Kolom 2) — Steps**: contoh `F2-F97` atau `F`
     * **Row 7 (Kolom 2) — Expected Result**: contoh `G2-G97` atau `G`
   - Mendukung pilih TC (`TC001`, `TC001,TC005`, `TC001-TC010`, `all`), `setting` (ubah konfigurasi Excel/Sheet/Kolom), `menu` (kembali ke Menu Utama), `home` (ubah kredensial), atau `exit`.
   - Jika tabel TC sudah ada di Confluence, aplikasi meng-update Kolom 2 pada Row 1 s/d Row 7 tanpa mengubah isi evidence di Row 9 & Row 10. Jika tabel TC belum ada di Confluence, aplikasi otomatis membuatkan tabel TC baru sesuai struktur halaman.
5. **Menu 2 — Upload Evidence (dari Folder Lokal)**:
   - Meminta `Path Evidence`, menampilkan rangkuman folder TC lokal serta TC di Confluence, dan mendukung selector `TC001`, `TC001,TC005`, `TC001-TC003`, `all`, `path`, `menu`, `home`, `exit`.

### 2. Mode Command Line Langsung

```powershell
cd "C:\Users\location"
.\.venv\Scripts\python.exe .\confluence_evidence.py --select TC001,TC003,TC004
```

Selector yang didukung:

- `all`
- `TC001`
- `TC001,TC003,TC004`
- `TC001-TC005`

### 3. Upload Massal & Sistem Batching

Saat memilih banyak TC atau `all`, aplikasi memproses pengunggahan secara bertahap dalam batch (default: 5 TC per batch, dapat disesuaikan dengan opsi `--batch-size`):
- Tiap batch mengunggah file attachment dan langsung menyimpan pembaruan ke tabel Confluence (`client.update_page`).
- Menghindari pemutusan koneksi paksa / rate limiting (`WinError 10054` / `RemoteDisconnected`) oleh reverse proxy atau firewall (WAF) melalui jeda waktu (*pacing delay*) dan auto-retry otomatis dengan exponential backoff.
- Jika terjadi gangguan jaringan di tengah jalan, TC pada batch sebelumnya sudah aman tersimpan permanen di Confluence. Saat script dijalankan kembali (`all`), TC yang sudah tersinkronisasi otomatis dilewati (skip).
- Deteksi duplikasi otomatis melewati pengunggahan ulang binary file attachment jika sudah ada di Confluence dengan ukuran yang identik.

Folder kosong dilewati. Folder `Database`, `Kafka`, dan `Log` masuk row 10. Folder lainnya (`Screen Capture`, `Screen Capture Android`, `Screen Capture iOS`, serta folder apa pun lainnya seperti `Test`, `CORE`, `PIS`, `NDS`, dsb.) otomatis dimasukkan ke row 9. Seluruh file teks berekstensi `.txt` (seperti `test.txt`, `log.txt`, `kafka.txt`, dll.) tidak di-upload sebagai attachment; isinya dibaca, di-escape, lalu di-paste langsung sebagai blok teks inline `<p>{content}</p>` di dalam expand kategori masing-masing. Seluruh file gambar (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`) otomatis di-upload sebagai attachment dan di-render menyamping (inline dalam paragraf yang sama) dengan ukuran **Large** (`<ac:image ac:height="400">`), sehingga gambar akan tersusun berjajar ke samping dan otomatis wrap ke baris baru jika lebar halaman penuh. File yang langsung berada di root folder TC dicoba dipetakan dari nama file (`db`, `database`, `kafka`, atau `log`).

Saat update halaman, script memeriksa semua folder/file di path lokal untuk TC yang dipilih, lalu melakukan `GET` ke Confluence dan membandingkan isinya:

- **Jika sudah sesuai**: Apabila seluruh kategori expand (`Screen Capture`, `Database`, `Kafka`, `Log`, dll.), daftar file attachment, serta isi teks inline pada tabel `TCxxx` di Confluence sudah sama persis dengan yang ada di path lokal, script akan **melewati (skip)** TC tersebut dan menampilkan pesan `TCxxx: Sudah berisi file dan sudah sesuai dengan path lokal (skip)`. Jika semua TC yang dipilih sudah sesuai, tidak ada request upload/update yang dikirim ke Confluence.
- **Jika belum sesuai**: Apabila ada expand yang belum ada, masih kosong, jumlah/nama file attachment berbeda dengan path lokal, atau isi teks `log.txt` / `kafka.txt` berubah, maka script akan meng-upload file yang diperlukan dan memperbarui isi expand pada tabel `TCxxx` di Confluence agar sesuai dengan path lokal.
- Expand yang title-nya tidak ada di folder evidence lokal untuk TC tersebut akan dihapus dari row 9/10 pada tabel TC terkait.
- Setiap `TCxxx` yang dipilih akan meng-update tabel `TCxxx` yang sesuai di halaman Confluence (dicocokkan berdasarkan baris `No. Test Case | TCxxx`), bukan menimpa tabel `TC001`. Nama file attachment di Confluence diberi prefix `TCxxx_<Kategori>_` secara otomatis agar file dengan nama sama antar-TC (misalnya `1. db.png` atau `1. core.png`) tidak saling menimpa.

Gunakan `--dry-run` untuk memeriksa daftar file tanpa request ke Confluence. Script mempertahankan storage XHTML lain, mengambil versi halaman terbaru, upload attachment, lalu update draft dengan version `+1`.

> Uji pertama sebaiknya dilakukan dengan `--select TC001 --dry-run`, lalu pada draft salinan atau halaman yang aman.
