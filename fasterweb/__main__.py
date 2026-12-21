"""Entry point:  python -m fasterweb            -> run the web server
                python -m fasterweb --set-password -> create/replace the admin login"""
import getpass
import sys

from . import auth, osdep, server


def set_password():
    print("Arma Forge - create admin login")
    user = input("Username [admin]: ").strip() or "admin"
    while True:
        pw = getpass.getpass("Password (min 10 characters): ")
        if len(pw) < 10:
            print("Too short.")
            continue
        if getpass.getpass("Repeat password: ") != pw:
            print("Passwords do not match.")
            continue
        break
    auth.set_password(user, pw)
    print(f"Saved. Start the web panel with {osdep.START_HINT}")


def main():
    if "--set-password" in sys.argv:
        set_password()
        return
    server.serve()


if __name__ == "__main__":
    main()
