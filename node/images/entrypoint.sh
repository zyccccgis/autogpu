#!/bin/sh
set -eu
umask 077
ssh-keygen -A
exec /usr/sbin/sshd -D -e -f /dev/null -o PermitRootLogin=no -o AllowUsers=gpu \
    -o AuthenticationMethods=password -o PasswordAuthentication=yes -o PermitEmptyPasswords=no \
    -o PubkeyAuthentication=no -o DisableForwarding=yes -o MaxAuthTries=3 \
    -o 'Subsystem=sftp internal-sftp'
