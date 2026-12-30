#!/bin/zsh
cd -- "${0:A:h}" || exit 1
for candidate in python3.14 python3.13 python3.12 python3.11 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    "$candidate" bootstrap.py "$@"
    result=$?
    if [ "$result" -ne 0 ]; then
      read -r "?Tekan Enter untuk menutup…"
    fi
    exit "$result"
  fi
done
print "Python 3.11+ belum ditemukan. Pasang Python dari https://www.python.org/downloads/ lalu buka kembali aplikasi."
read -r "?Tekan Enter untuk menutup…"
exit 1
