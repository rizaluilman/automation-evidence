============================================================
                AUTOMATION UPLOAD EVIDENCE
============================================================

Paket otomasi upload evidence testing dari folder lokal (TCxxx) 
ke halaman Confluence (Row 9 & Row 10).

------------------------------------------------------------
1. CARA MENJALANKAN (SANGAT MUDAH)
------------------------------------------------------------
Download
automation evidence.zip kemudian extract

Cukup KLIK 2x file:
   run.bat

- JIKA SUDAH ADA PYTHON:
  Aplikasi langsung terbuka otomatis.

- JIKA BELUM ADA PYTHON DI LAPTOP:
  run.bat akan OTOMATIS MENDOWNLOAD & MENGINSTALL Python 
  secara silent (tanpa perlu repot download manual atau atur PATH).
  Setelah selesai install otomatis, aplikasi langsung berjalan!

------------------------------------------------------------
2. ALUR PENGGUNAAN APLIKASI
------------------------------------------------------------
Setelah aplikasi terbuka di layar Command Prompt:

1. Masukkan Page ID:
   (ID halaman Confluence tujuan, bisa dilihat dari URL Confluence)
2. Masukkan Personal Token:
   (Personal Access Token Confluence Anda)
3. Masukkan Path Evidence:
   (Path folder utama yang di dalamnya terdapat folder TC001, TC002, dst.)

Contoh tampilan menu setelah input:
------------------------------------------------------------
Folder TC terdeteksi: TC001 - TC096 (96 TC)
TC Conflue terdeteksi: TC001 - TC096 (96 TC)

Format select:
TC001 -> untuk upload 1 TC tertentu
TC001,TC005 -> untuk upload beberapa TC tertentu
TC001-TC003 -> untuk upload TC dalam range
all -> untuk upload semua TC
home -> untuk Kembali ke halaman setup awal
exit -> untuk keluar
------------------------------------------------------------

Select TC: 

------------------------------------------------------------
3. STRUKTUR FOLDER EVIDENCE
------------------------------------------------------------
Pastikan struktur folder lokal Anda seperti ini:

Folder Evidence Utama /
  ├── TC001/
  │    ├── Screen Capture/         --> otomatis masuk Row 9 (berjejer ke samping)
  │    │     ├── 1. image.png
  │    │     └── 2. image.png
  │    ├── Database/               --> otomatis masuk Row 10 (expand Database)
  │    │     └── 1. image.png
  │    ├── Log/                    --> otomatis masuk Row 10 sebagai teks inline
  │    │     └── log.txt
  │    └── Kafka/                  --> otomatis masuk Row 10 sebagai teks inline
  │          └── kafka.txt
  ├── TC002/
  └── ...

------------------------------------------------------------
4. TIPS & CATATAN PENTING
------------------------------------------------------------
1. Fitur Cek & Skip Otomatis:
   Jika suatu TC sudah pernah di-upload dan isinya di Confluence sudah
   sama persis dengan lokal, script otomatis men-skip TC tersebut.
   Script hanya akan meng-update jika ada perbedaan file atau isi teks.

2. Jangan Buka Mode Edit di Browser:
   Pastikan halaman Confluence tidak sedang dibuka dalam mode 'Edit' (draft)
   di tab browser saat aplikasi dijalankan, agar perubahan tidak tertimpa
   oleh draft lama browser.
============================================================
