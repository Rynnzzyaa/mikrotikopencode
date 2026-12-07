# MikroTik OpenCode Workspace Rules

Folder ini berisi toolkit CLI (`mt.py`) untuk menginspeksi dan mengkonfigurasi router MikroTik (RouterOS v6 maupun v7) secara langsung dari OpenCode.

## Cara Menggunakan `mt.py`
1. Pastikan file `.env` sudah dibuat dari `.env.example` (berisi `MIKROTIK_HOST`, `MIKROTIK_MODE`, `MIKROTIK_USER`, `MIKROTIK_PASS` / `MIKROTIK_SSH_KEY`).
2. Cek koneksi terlebih dahulu:
   `python mt.py test`
3. Jalankan perintah RouterOS:
   `python mt.py cmd "/ip/address/print"`
   `python mt.py cmd "/interface/print"`
4. Khusus mode `rest` (RouterOS v7+):
   `python mt.py rest GET /ip/firewall/filter`

## Aturan Keamanan WAJIB (Anti-Lockout)
1. **Selalu backup sebelum mengubah konfigurasi:** Jalankan `python mt.py backup` sebelum membuat perubahan pada firewall, bridge, VLAN, routing, atau IP address.
2. **Jangan pernah mengunci akses sendiri:**
   - Sebelum mengubah `/ip/address`, `/interface/bridge`, atau `/ip/firewall/filter`, periksa dulu IP laptop saat ini dan interface mana yang dipakai untuk mengakses router.
   - Jangan menambahkan rule `drop` di chain `input` sebelum memastikan rule `accept` untuk subnet LAN manajemen / akses admin berada di urutan atas.
3. **Konfirmasi dulu untuk aksi berisiko:** Minta konfirmasi eksplisit dari user sebelum menjalankan perintah destruktif (`/system/reset-configuration`, menghapus semua firewall rules, menonaktifkan interface WAN/LAN utama, atau reboot).
4. **Jangan pernah membocorkan kredensial:** Jangan tampilkan atau commit isi `.env` atau password ke output publik / Git.
