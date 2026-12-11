import os
from qgis.PyQt.QtCore import QSettings

qs = QSettings(os.getenv('QGIS_INI_PATH', 'QGIS3.ini'), QSettings.IniFormat)
qs.beginGroup('PostgreSQL/connections/IERS PostGIS')
qs.setValue('service', '')
qs.setValue('host', os.getenv('POSTGRES_HOST', 'localhost'))
qs.setValue('port', os.getenv('POSTGRES_PORT', '5434'))
qs.setValue('database', os.getenv('POSTGRES_DB', 'emergency_db'))
qs.setValue('username', os.getenv('POSTGRES_USER', 'iers_user'))
qs.setValue('password', os.getenv('POSTGRES_PASSWORD', ''))
qs.setValue('authcfg', '')
qs.setValue('sslmode', 'SslDisable')
qs.setValue('publicOnly', False)
qs.setValue('geometryColumnsOnly', False)
qs.setValue('dontResolveType', False)
qs.setValue('allowGeometrylessTables', False)
qs.setValue('saveUsername', True)
qs.setValue('savePassword', True)
qs.setValue('estimatedMetadata', False)
qs.setValue('projectsInDatabase', False)
qs.setValue('metadataInDatabase', False)
qs.setValue('session_role', '')
qs.setValue('allowRasterOverviewTables', False)
qs.setValue('schema', 'iers')
qs.endGroup()

qs.beginGroup('PostgreSQL/connections')
qs.setValue('selected', 'IERS PostGIS')
qs.endGroup()

# Also ensure DB Manager and Browser have expanded path for IERS PostGIS
expanded = qs.value('browser/expandedPaths', '')
if 'pg:/IERS PostGIS' not in str(expanded):
    qs.setValue('browser/expandedPaths', f'{expanded}, pg:/IERS PostGIS/iers')

qs.sync()
print('Successfully configured IERS PostGIS in QGIS3.ini!')
