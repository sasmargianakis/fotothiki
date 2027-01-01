# System libraries inside the Linux AppImage (Fotothiki 2.0.0 to 2.6.0, x86_64; the versions are those of the 2.5.1 and 2.6.0 builds)

The release AppImage is built in an Ubuntu 22.04 container (`packaging/linux/build_in_container.sh`). PyInstaller
copies these libraries from that system into the bundle, unmodified. Each package's copyright file is next to
this file as `<package>.txt`. Their source is the Ubuntu source package of the same version
(`apt-get source <source package>=<version>` on Ubuntu 22.04, or https://launchpad.net/ubuntu/+source/<source package>);
Python 3.13 comes from the deadsnakes archive (https://launchpad.net/~deadsnakes/+archive/ubuntu/ppa).

| Package | Version | Source package | Files in the bundle |
|---|---|---|---|
| libblkid1 | 2.37.2-4ubuntu3.6 | util-linux | libblkid.so.1 |
| libbrotli1 | 1.0.9-2ubuntu0.1 | brotli | libbrotlicommon.so.1, libbrotlidec.so.1 |
| libbsd0 | 0.11.5-1 | libbsd | libbsd.so.0 |
| libffi8 | 3.4.2-4 | libffi | libffi.so.8 |
| libfontconfig1 | 2.13.1-4.2ubuntu5 | fontconfig | libfontconfig.so.1 |
| libfreetype6 | 2.11.1+dfsg-1ubuntu0.4 | freetype | libfreetype.so.6 |
| libgbm1 | 23.2.1-1ubuntu3.1~22.04.4 | mesa | libgbm.so.1 |
| libgcrypt20 | 1.9.4-3ubuntu3.3 | libgcrypt20 | libgcrypt.so.20 |
| libglib2.0-0 | 2.72.4-0ubuntu2.11 | glib2.0 | libgio-2.0.so.0, libglib-2.0.so.0, libgmodule-2.0.so.0, libgobject-2.0.so.0, libgthread-2.0.so.0 |
| libgssapi-krb5-2 | 1.19.2-2ubuntu0.13 | krb5 | libgssapi_krb5.so.2 |
| libk5crypto3 | 1.19.2-2ubuntu0.13 | krb5 | libk5crypto.so.3 |
| libkrb5-3 | 1.19.2-2ubuntu0.13 | krb5 | libkrb5.so.3 |
| libkrb5support0 | 1.19.2-2ubuntu0.13 | krb5 | libkrb5support.so.0 |
| liblz4-1 | 1.9.3-2build2 | lz4 | liblz4.so.1 |
| libmd0 | 1.0.4-1build1 | libmd | libmd.so.0 |
| libmount1 | 2.37.2-4ubuntu3.6 | util-linux | libmount.so.1 |
| libpcre2-8-0 | 10.39-3ubuntu0.2 | pcre2 | libpcre2-8.so.0 |
| libpng16-16 | 1.6.37-3ubuntu0.7 | libpng1.6 | libpng16.so.16 |
| libpython3.13 | 3.13.18-1+jammy1 | python3.13 | libpython3.13.so.1.0 |
| libpython3.13-stdlib | 3.13.18-1+jammy1 | python3.13 | 26 standard-library extension modules (25 in 2.0.0) |
| libsqlite3-0 | 3.37.2-2ubuntu0.13 | sqlite3 | libsqlite3.so.0 |
| libssl3 | 3.0.2-0ubuntu1.31 | openssl | libcrypto.so.3, libssl.so.3 |
| libstdc++6 | 12.3.0-1ubuntu1~22.04.5 | gcc-12 | libstdc++.so.6 |
| libsystemd0 | 249.11-0ubuntu3.23 | systemd | libsystemd.so.0 |
| libuuid1 | 2.37.2-4ubuntu3.6 | util-linux | libuuid.so.1 |
| libx11-6 | 2:1.7.5-1ubuntu0.4 | libx11 | libX11.so.6 |
| libx11-xcb1 | 2:1.7.5-1ubuntu0.4 | libx11 | libX11-xcb.so.1 |
| libxau6 | 1:1.0.9-1build5 | libxau | libXau.so.6 |
| libxcb-cursor0 | 0.1.1-4ubuntu1 | xcb-util-cursor | libxcb-cursor.so.0 |
| libxcb-glx0 | 1.14-3ubuntu3 | libxcb | libxcb-glx.so.0 |
| libxcb-image0 | 0.4.0-2 | xcb-util-image | libxcb-image.so.0 |
| libxcb-randr0 | 1.14-3ubuntu3 | libxcb | libxcb-randr.so.0 |
| libxcb-render-util0 | 0.3.9-1build3 | xcb-util-renderutil | libxcb-render-util.so.0 |
| libxcb-render0 | 1.14-3ubuntu3 | libxcb | libxcb-render.so.0 |
| libxcb-shm0 | 1.14-3ubuntu3 | libxcb | libxcb-shm.so.0 |
| libxcb-sync1 | 1.14-3ubuntu3 | libxcb | libxcb-sync.so.1 |
| libxcb-util1 | 0.4.0-1build2 | xcb-util | libxcb-util.so.1 |
| libxcb-xfixes0 | 1.14-3ubuntu3 | libxcb | libxcb-xfixes.so.0 |
| libxdmcp6 | 1:1.1.3-0ubuntu5 | libxdmcp | libXdmcp.so.6 |
| libxkbcommon0 | 1.4.0-1 | libxkbcommon | libxkbcommon.so.0 |
| libzstd1 | 1.4.8+dfsg-3build1 | libzstd | libzstd.so.1 |
