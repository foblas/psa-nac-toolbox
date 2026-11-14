#!/bin/sh

DIR=/tmp/ssh
cd "$DIR" || exit 1

chmod 700 /tmp/ssh/dropbear /tmp/ssh/dropbearkey
chmod 755 /tmp/ssh/scp
#chmod +x /tmp/ssh/dropbearkey

# Generate SSH host key if necessary
if [ ! -f hostkey ]; then
    echo "Generating SSH host key..."
    ./dropbearkey -t ed25519 -f hostkey || exit 1
fi

ln -s /tmp/ssh/scp /tmp/scp
iptables -I INPUT 1 -p tcp --dport 2222 -j ACCEPT
iptables -I OUTPUT 1 -p tcp --sport 2222 -j ACCEPT

/tmp/ssh/dropbear -F -B -p 2222 -r /tmp/ssh/hostkey