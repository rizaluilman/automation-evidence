# Confluence evidence uploader

CLI untuk meng-upload evidence dari folder `TCxxx` ke attachment Confluence dan mengisi cell terakhir pada row 9 (screen capture) serta row 10 (database, Kafka, log).

## Konfigurasi

Jangan menyimpan token di source code atau commit. Set environment variable berikut pada PowerShell:

```powershell
$env:CONFLUENCE_BASE_URL = "https://confluence.bri.co.id"
$env:CONFLUENCE_PAGE_ID = "2273465619"
$env:CONFLUENCE_USERNAME = ""
$env:CONFLUENCE_TOKEN = "<personal-access-token>"
$env:PATH_ROOT_EVIDENCE = "C:\Users\entru\OneDrive\Documents\automation\nds-nomor-ln\evidence\NDS Nomor LN"
```

Untuk Personal Access Token, isi `CONFLUENCE_TOKEN` dengan token saja dan jangan set `CONFLUENCE_USERNAME`; script akan memakai `Authorization: Bearer`. Jika server Anda memakai Basic Auth, gunakan format `username:token` atau set `CONFLUENCE_USERNAME`. Nilai URL pada draft yang dibagikan tidak digunakan sebagai kredensial; gunakan base URL dan page ID.

## Menjalankan

### 1. Mode Aplikasi CLI Interaktif (Rekomendasi)

Cukup jalankan `run.bat` (bisa klik 2x dari File Explorer atau jalankan di PowerShell):

```powershell
cd "C:\Users\entru\OneDrive\Documents\automation\nds-nomor-ln"
.\run.bat
```

Atau langsung menggunakan Python dari `.venv`:

```powershell
cd "C:\Users\entru\OneDrive\Documents\automation\nds-nomor-ln"
.\.venv\Scripts\python.exe .\confluence_evidence.py
```

Saat aplikasi terbuka:
1. Menampilkan judul **Automation Upload Evidence** dan pesan selamat datang.
2. Meminta input:
   ```text
   Masukkan Page ID: 
   Masukkan Personal Token: 
   Masukkan Path Evidence: 
   ```
3. Menampilkan rangkuman folder TC di lokal serta TC yang terdeteksi di Confluence.
4. Menampilkan panduan selector:
   ```text
   Format select:
   TC001 -> untuk upload 1 TC 
   TC001,TC005 -> untuk upload beberapa TC tertentu
   TC001-TC003 -> untuk upload TC dalam range
   all -> untuk upload semua TC
   home -> untuk kembali ke halaman setup awal
   exit -> untuk keluar
   ```

### 2. Mode Command Line Langsung

```powershell
cd "C:\Users\entru\OneDrive\Documents\automation\nds-nomor-ln"
.\.venv\Scripts\python.exe .\confluence_evidence.py --select TC001,TC003,TC004
```

Selector yang didukung:

- `all`
- `TC001`
- `TC001,TC003,TC004`
- `TC001-TC005`

Folder kosong dilewati. Folder `Screen Capture`, `Screen Capture Android`, dan `Screen Capture iOS` masuk row 9. Folder `Database`, `Kafka`, dan `Log` masuk row 10. File gambar (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`) otomatis di-render menyamping (inline dalam paragraf yang sama) dengan ukuran **Large** (`<ac:image ac:height="400">`), sehingga gambar akan tersusun berjajar ke samping dan otomatis wrap ke baris baru jika lebar halaman penuh. File yang langsung berada di folder TC dicoba dipetakan dari nama file (`db`, `database`, `kafka`, atau `log`). File teks pada kategori `Log` dan `Kafka` (baik di dalam subfolder `Log`/`Kafka` maupun langsung di root folder `TCxxx` seperti `log.txt` dan `kafka.txt`) tidak di-upload sebagai attachment; isinya dibaca, di-escape, lalu di-paste langsung sebagai blok teks di dalam expand `Log` atau `Kafka`.

Saat update halaman, script memeriksa semua folder/file di path lokal untuk TC yang dipilih, lalu melakukan `GET` ke Confluence dan membandingkan isinya:

- **Jika sudah sesuai**: Apabila seluruh kategori expand (`Screen Capture`, `Database`, `Kafka`, `Log`, dll.), daftar file attachment, serta isi teks inline pada tabel `TCxxx` di Confluence sudah sama persis dengan yang ada di path lokal, script akan **melewati (skip)** TC tersebut dan menampilkan pesan `TCxxx: Sudah berisi file dan sudah sesuai dengan path lokal (skip)`. Jika semua TC yang dipilih sudah sesuai, tidak ada request upload/update yang dikirim ke Confluence.
- **Jika belum sesuai**: Apabila ada expand yang belum ada, masih kosong, jumlah/nama file attachment berbeda dengan path lokal, atau isi teks `log.txt` / `kafka.txt` berubah, maka script akan meng-upload file yang diperlukan dan memperbarui isi expand pada tabel `TCxxx` di Confluence agar sesuai dengan path lokal.
- Expand yang title-nya tidak ada di folder evidence lokal untuk TC tersebut akan dihapus dari row 9/10 pada tabel TC terkait.
- Setiap `TCxxx` yang dipilih akan meng-update tabel `TCxxx` yang sesuai di halaman Confluence (dicocokkan berdasarkan baris `No. Test Case | TCxxx`), bukan menimpa tabel `TC001`. Nama file attachment di Confluence diberi prefix `TCxxx_<Kategori>_` secara otomatis agar file dengan nama sama antar-TC (misalnya `1. db.png` atau `1. core.png`) tidak saling menimpa.

Gunakan `--dry-run` untuk memeriksa daftar file tanpa request ke Confluence. Script mempertahankan storage XHTML lain, mengambil versi halaman terbaru, upload attachment, lalu update draft dengan version `+1`.

> Uji pertama sebaiknya dilakukan dengan `--select TC001 --dry-run`, lalu pada draft salinan atau halaman yang aman.
