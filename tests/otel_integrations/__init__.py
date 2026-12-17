import sys
from importlib.metadata import version

from packaging.version import Version

# mysql.connector.network imports ssl.PROTOCOL_TLSv1, removed in Python 3.15.
mysql_connector_incompatible = sys.version_info >= (3, 15) and Version(version('mysql-connector-python')) <= Version(
    '26.10.0'
)
