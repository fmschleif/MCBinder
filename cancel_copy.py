"""Request cancellation on one mounted JoyMC filesystem, from a second terminal."""
import argparse
import socket
from copy_control import endpoint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mountpoint')
    args = parser.parse_args()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect(str(endpoint(args.mountpoint)))
            connection.sendall(b'cancel\n')
            print(connection.recv(1024).decode().strip())
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f'Cannot contact JoyMC mount: {exc}\n')


if __name__ == '__main__':
    main()
