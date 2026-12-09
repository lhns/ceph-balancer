#!/usr/bin/python3
# The `ceph` CLI of the image (installed as /usr/local/bin/ceph, ahead of /usr/bin/ceph in PATH): the upstream CLI,
# except that commands of the mgr (pg dump, osd df, ...) go to the mon, which checks them against the client's mon
# caps and proxies them to the active mgr. The upstream CLI sends them to the mgr itself, which needs the mgr map,
# and the mon hands out the mgr map only with `allow service mon r`: that cap also allows `config dump`, which shows
# every secret in the mon config database. Without the mgr map client.balancer needs no mgr caps and no mon service cap.
import runpy
import sys

import ceph_argparse

_send_command = ceph_argparse.send_command


def send_command(cluster, target=('mon', ''), *args, **kwargs):
    if target[0] == 'mon-mgr':  # ceph_argparse's target for commands flagged MGR
        target = ('mon', '')
    return _send_command(cluster, target, *args, **kwargs)


ceph_argparse.send_command = send_command
sys.argv[0] = '/usr/bin/ceph'
runpy.run_path('/usr/bin/ceph', run_name='__main__')
