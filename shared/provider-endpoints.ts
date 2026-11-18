export const DALLAS_ZONING_URL = 'https://gis.dallascityhall.com/arcgis/rest/services/sdc_public/Zoning/MapServer'
export const DALLAS_BASE_ZONING_LAYER = 15
export const DALLAS_OVERLAY_LAYER_IDS = [0, 2, 4, 5, 7, 8, 9, 12, 14, 16, 17, 18, 19]

const houstonBoundaries = 'https://www.gis.hctx.net/arcgis/rest/services/CoH/CoH_Boundaries/MapServer'
export const HOUSTON_CITY_LIMIT_URL = `${houstonBoundaries}/2`
export const HOUSTON_ETJ_URL = `${houstonBoundaries}/1`
export const HOUSTON_CITY_LIMIT_FIELDS = 'SERVICE_TY,COMMENTS,ANNEXATION'
export const HOUSTON_ETJ_FIELDS = 'OBJECTID'

export const EPA_SEWERSHED_URL = 'https://services.arcgis.com/cJ9YHowT8TU7DUyn/arcgis/rest/services/National_Sewershed_Web_Map_Internal_WFL1/FeatureServer/0'
export const EPA_SEWERSHED_FIELDS = 'CWNS_ID,FACILITY_NAME,Method,Mean_Prob,Source,NPDES_ID,ECHO_URL'
