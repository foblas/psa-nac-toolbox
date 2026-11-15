#!/bin/sh
[ -n "$SSH_ORIGINAL_COMMAND" ] && exec /bin/sh -c "$SSH_ORIGINAL_COMMAND"
. /etc/profile
PATH=/tmp/ssh:$PATH; export PATH
exec /bin/sh
