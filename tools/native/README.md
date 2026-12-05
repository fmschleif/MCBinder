# Altirra IPC helper

Test-only Wine executable, GPL-3.0-only. Source is `altirra_ipc.c`.
It forwards debugger commands to the single Altirra window in a private
Wine prefix. It does not attach to an existing user emulator session.

Rebuild with MinGW-w64, for example:

```sh
x86_64-w64-mingw32-gcc -O2 -Wall -Wextra altirra_ipc.c -o altirra_ipc.exe
```

Used only for the Altirra tests; physical disk access does not require Wine,
Altirra, this executable or any Atari XEX.
