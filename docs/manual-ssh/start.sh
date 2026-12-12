#!/bin/sh
# Start the SSH server by hand, on port 2222. Needs dropbearmulti next to it in /tmp/ssh.

DIR=/tmp/ssh
cd "$DIR" || exit 1

# One program for everything; the name it is started by selects the applet
chmod 755 dropbearmulti || exit 1
for a in dropbear dropbearkey scp dbclient; do
    ln -sf dropbearmulti "$a"
done

# Generate SSH host key if necessary
if [ ! -f hostkey ]; then
    echo "Generating SSH host key..."
    ./dropbearkey -t ed25519 -f hostkey || exit 1
fi

iptables -I INPUT 1 -p tcp --dport 2222 -j ACCEPT
iptables -I OUTPUT 1 -p tcp --sport 2222 -j ACCEPT

/tmp/ssh/dropbear -F -B -p 2222 -r /tmp/ssh/hostkey
