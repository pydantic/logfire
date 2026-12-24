import ssl
import sys
from importlib import import_module

mysql_connector_incompatible = False
if sys.version_info >= (3, 15):
    try:
        import_module('mysql.connector')
    except AttributeError as exc:
        # Some connector releases still reference ssl.PROTOCOL_TLSv1, removed in Python 3.15.
        if exc.obj is not ssl or exc.name != 'PROTOCOL_TLSv1':
            raise
        mysql_connector_incompatible = True
