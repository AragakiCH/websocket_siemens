import { Language } from '../models/plc';
import { WidgetKind } from '../models/widget';

// Central translation dictionary. Every user-visible string in the app is
// keyed here so the ES/EN toggle in Configuración switches the whole UI.

type Dict = Record<string, string>;

const es: Dict = {
  // Login
  'login.subtitle': 'Conéctese a su controlador para comenzar',
  'login.ip': 'Dirección IP del PLC',
  'login.user': 'Usuario',
  'login.password': 'Contraseña',
  'login.connect': 'Conectar',
  'login.connecting': 'Conectando…',
  'login.emulated': 'Entorno emulado · Sin comunicación real con PLC',

  // Login - selección de marca (Siemens / Rexroth)
  'login.vendor': 'Marca del PLC',
  'login.vendorSiemens': 'Siemens',
  'login.vendorRexroth': 'Rexroth',
  'login.vendorAllenBradley': 'Allen-Bradley',
  'login.vendorAllenBradleyHint': 'ControlLogix · CompactLogix · Micro800 · EtherNet/IP, sin credenciales',
  'login.slot': 'Slot del procesador',
  'login.slotHint': '0 en CompactLogix y Micro800; en ControlLogix, el del módulo CPU en el chasis.',
  'login.identify': 'Identificar',
  'login.identifying': 'Identificando…',
  'login.vendorSiemensHint': 'S7-1500 · S7-1200 · S7-300/400 · OPC UA o S7comm',
  'login.s7Transport': 'Cómo conectar',
  'login.s7Opcua': 'OPC UA (4840)',
  'login.s7OpcuaHint': 'S7-1500, o S7-1200 con FW ≥ 4.4 y servidor OPC UA activado. Descubre los DB solo.',
  'login.s7comm': 'S7comm (102)',
  'login.s7commHint': 'S7-1200 sin OPC UA, S7-300/400. En TIA: "Permitir acceso PUT/GET" en la CPU y DB sin "Acceso optimizado". Los tags se escriben a mano.',
  'login.s7Rack': 'Rack',
  'login.s7Slot': 'Slot',
  'login.s7Import': 'Variables del PLC',
  'login.s7PasteTitle': 'Copia las variables desde TIA Portal',
  'login.s7PasteStep1': 'Abre el DB en TIA (doble clic en «Data_block_1»).',
  'login.s7PasteStep2': 'Clic en la primera variable, Ctrl+A y Ctrl+C.',
  'login.s7PasteStep3': 'Pega aquí con Ctrl+V. La app saca nombres, tipos y direcciones sola.',
  'login.s7PastePlaceholder': 'Pega aquí las filas copiadas del DB…',
  'login.s7PasteRead': 'Leer variables',
  'login.s7ImportDrop': 'O arrastra aquí ficheros .db de TIA («Generate source from blocks»)',
  'login.s7ImportHow': 'Un S7-1200 no puede decir los nombres de sus variables por S7comm: están en el proyecto de TIA. Por eso se copian de allí; después la app las lee sola del PLC.',
  'login.s7Importing': 'Leyendo variables…',
  'login.s7Manual': 'Escribir la lista a mano',
  'login.s7DbNumber': 'DB nº',
  'login.s7Tags': 'Tags a leer (uno por línea: nombre;DB;offset;TIPO)',
  'login.s7TagsHint': 'El offset sale de la columna «Offset» del DB en TIA. Tipos: BOOL (offset con bit, 4.0), INT, DINT, REAL, LREAL, STRING[n], WORD, DWORD, BYTE…',
  'login.needTags': 'Sube los ficheros .db de TIA (o escribe la lista a mano) y marca al menos una variable.',
  'login.vendorRexrothHint': 'ctrlX CORE · Data Layer (HTTPS) · Usuario y contraseña',
  'login.app': 'Aplicación',
  'login.program': 'Programa',
  'login.search': 'Buscar',
  'login.searching': 'Buscando…',
  'login.selectApp': 'Seleccione una aplicación…',
  'login.selectProgram': 'Seleccione un programa…',
  'login.appsFound': 'aplicación(es) encontrada(s)',
  'login.programsFound': 'programa(s) encontrado(s)',
  'login.needCreds': 'Ingrese IP, usuario y contraseña para buscar.',
  'login.needProgram': 'Seleccione un programa antes de conectar.',
  'login.searchHint': 'Pulse Buscar para listar lo publicado en el PLC.',
  'login.connectError': 'No se pudo agregar el PLC.',

  // ── Acceso a Psi Core (pantalla Login / Registro) ────────────
  'auth.brandTagline':
  'Supervisión, historización y diseño de pantallas para tus PLC, en un solo lugar.',
  'auth.feat1Title': 'Datos en vivo',
  'auth.feat1Desc': 'Lectura por OPC UA y difusión por WebSocket, sin recargar.',
  'auth.feat2Title': 'Historización',
  'auth.feat2Desc': 'Guarda cada cambio en MySQL, PostgreSQL o SQL Server.',
  'auth.feat3Title': 'Multimarca',
  'auth.feat3Desc': 'Siemens S7-1500 y Bosch Rexroth ctrlX CORE a la vez.',

  'auth.tabsLabel': 'Acceder o crear cuenta',
  'auth.tabLogin': 'Entrar',
  'auth.tabSignup': 'Crear cuenta',
  'auth.loginTitle': 'Bienvenido de vuelta',
  'auth.loginSubtitle': 'Ingresa tus credenciales para continuar.',
  'auth.signupTitle': 'Crear una cuenta',
  'auth.signupSubtitle': 'Completa los datos del nuevo usuario.',

  'auth.user': 'Usuario',
  'auth.userPlaceholder': 'operador01',
  'auth.email': 'Correo electrónico',
  'auth.emailHint': 'Opcional. Se usa para recuperar la contraseña.',
  'auth.password': 'Contraseña',
  'auth.confirm': 'Confirmar contraseña',
  'auth.category': 'Categoría',
  'auth.status': 'Estado',
  'auth.accessLegend': 'Permisos de la cuenta',
  'auth.algoNote':
  'El algoritmo de hash lo elige el servidor al guardar. La contraseña nunca se almacena en claro.',

  'auth.showPass': 'Mostrar contraseña',
  'auth.hidePass': 'Ocultar contraseña',
  'auth.remember': 'Mantener la sesión iniciada',
  'auth.forgot': '¿Olvidaste tu contraseña?',
  'auth.enterBtn': 'Entrar',
  'auth.entering': 'Entrando…',
  'auth.createBtn': 'Crear cuenta',
  'auth.creating': 'Creando…',
  'auth.noAccount': '¿No tienes cuenta?',
  'auth.haveAccount': '¿Ya tienes cuenta?',

  'auth.strength0': 'Contraseña débil',
  'auth.strength1': 'Contraseña aceptable',
  'auth.strength2': 'Contraseña buena',
  'auth.strength3': 'Contraseña fuerte',

  'auth.errUserRequired': 'Escribe tu usuario.',
  'auth.errUserShort': 'El usuario necesita al menos 3 caracteres.',
  'auth.errUserLong': 'El usuario no puede pasar de 80 caracteres.',
  'auth.errPassRequired': 'Escribe tu contraseña.',
  'auth.errPassShort': 'La contraseña necesita al menos 8 caracteres.',
  'auth.errConfirmRequired': 'Repite la contraseña.',
  'auth.errConfirmMismatch': 'Las contraseñas no coinciden.',
  'auth.errMailInvalid': 'Ese correo no tiene un formato válido.',
  'auth.errMailLong': 'El correo no puede pasar de 160 caracteres.',

  // ── Estado real del sistema de cuentas ──────────────────────
  'auth.checking': 'Comprobando el estado del sistema…',
  'auth.noBackend':
  'No se puede contactar con el servidor. Comprueba que el backend esté en marcha.',
  'auth.noDbTitle': 'No hay base de datos de cuentas',
  'auth.noDbBody':
  'Las cuentas viven en la tabla «usuarios» de una base de datos, y todavía no hay ninguna conectada. Da de alta la conexión y ejecuta el script del esquema antes de crear el primer acceso.',
  'auth.firstAccountTitle': 'Primera cuenta del sistema',
  'auth.firstAccountBody':
  'Todavía no existe ninguna cuenta. Esta se creará como Supervisor —hace falta un administrador inicial— y a partir de ahí solo un Supervisor podrá dar de alta a los demás.',
  'auth.categoryLocked': 'La primera cuenta es siempre Supervisor.',
  'auth.signupClosedTitle': 'El registro está cerrado',
  'auth.signupClosedBody':
  'Ya existe al menos una cuenta. Las nuevas las crea un Supervisor desde la gestión de usuarios; así nadie se da de alta solo con permisos que no le corresponden.',

  // ── Selector y badge de base de datos ───────────────────────
  'auth.dbPicker': 'Base de datos',
  'auth.dbPickerHint':
  'Cada base tiene sus propias cuentas: una creada aquí no existe en las demás. Se recuerda la última con la que entraste.',
  'auth.dbPickerOffline':
  'Esa base no responde ahora mismo. Entrar fallará hasta que vuelva.',
  'auth.dbLabel': 'Cuentas en',
  'auth.dbChange': 'Cambiar',
  'auth.dbOnline': 'conectada',
  'auth.dbOffline': 'sin conexión',
  // Por qué no responde. "sin conexión" a secas obliga a adivinar entre un
  // servidor apagado, una contraseña cambiada y una base BORRADA, que son
  // tres arreglos distintos — y solo el último se puede resolver desde aquí.
  'auth.dbGone': 'ya no existe',
  'auth.dbNoServer': 'servidor no responde',
  'auth.dbBadCreds': 'credenciales rechazadas',
  'auth.dbGoneHint':
  'Esa base ya no está en el servidor: la conexión sigue guardada, pero la base fue borrada o nunca llegó a crearse. Puedes volver a crearla desde aquí.',
  'auth.dbNotFixed':
  'No hay PLC_AUTH_DB_ID en el .env: se está usando la primera conexión de la lista. Fíjala para que no cambie sola al agregar otra base.',
  'auth.dbUnknown': 'sin determinar',

  // ── Contraseña olvidada ─────────────────────────────────────
  'auth.forgotTitle': 'Recuperar el acceso',
  'auth.forgotBody':
  'No hay restablecimiento por correo: en un HMI de planta esa vía es un camino de entrada más. Pídele a un Supervisor que te asigne una contraseña nueva; al hacerlo se cierran todas tus sesiones abiertas.',
  'auth.forgotClose': 'Entendido',

  'auth.rememberHint':
  'Sin marcar, la sesión se cierra al cerrar la pestaña. Déjalo sin marcar en equipos compartidos.',

  'auth.devShortcut':
  'Atajo de desarrollo activo: el botón entra directo sin validar nada. Ponlo en false en ATAJO_DEV (Login.tsx) para probar el formulario.',

  // Main menu
  'menu.connectedTo': 'Conectado a',
  'menu.logout': 'Salir',
  'menu.title': '¿Qué desea hacer?',
  'menu.subtitle': 'Seleccione un módulo para continuar',
  'menu.configTitle': 'Configuración',
  'menu.configDesc':
  'Prepare las variables del PLC y ajustes generales del sistema.',
  'menu.mainTitle': 'Vista Principal',
  'menu.mainDesc': 'Diseñe su pantalla HMI con widgets y datos en tiempo real.',
  'menu.open': 'Abrir',



  // Proyectos del HMI (el nivel que agrupa pantallas)
  'projects.title': 'Proyectos',
  'projects.new': 'Nuevo proyecto',
  'projects.defaultName': 'Proyecto',
  'projects.none': 'Sin proyecto',
  'projects.loading': 'Cargando proyectos…',
  'projects.switchHint':
  'Cambiar de proyecto. Cada proyecto tiene sus propias pantallas.',
  'projects.rename': 'Renombrar proyecto',
  'projects.export': 'Exportar proyecto a un fichero',
  'projects.exported': 'Proyecto descargado:',
  'projects.import': 'Importar',
  'projects.importHint':
  'Crear un proyecto a partir de un fichero exportado. No sobrescribe nada de lo que ya hay.',
  'projects.importedScreens': 'pantallas importadas',
  'projects.importedRenamed':
  'pantallas se renombraron porque ya existía una con su nombre interno.',
  'projects.importedWidgets': 'widgets personalizados nuevos o actualizados.',
  'projects.importedWidgetsKept':
  'widgets personalizados ya estaban aquí idénticos.',
  'projects.importedConstants': 'constantes de faceplate creadas.',
  'projects.importedConstantsConflict':
  'Estas constantes de faceplate no se pudieron crear:',
  'projects.importedCategories': 'categorías propias de la paleta recreadas',
  'projects.importedCategorized': 'widgets colocados en su categoría.',
  'projects.importedAccounts': 'cuentas nuevas',
  'projects.importedMissing':
  'El proyecto usa widgets personalizados que no venían en el fichero ni están en este equipo, y saldrán como cajas vacías:',
  'projects.importedVars': 'variables internas creadas.',
  'projects.importedVarsKept':
  'variables internas ya existían aquí y se han conservado tal cual.',
  'projects.importedVarsConflict':
  'Ojo: estas variables internas existen aquí con OTRO tipo, así que los widgets enlazados mostrarán algo que no encaja:',
  'projects.importedDbs':
  'conexiones a base de datos añadidas (desactivadas y sin contraseña: ponla y pruébala en Bases de datos).',
  'projects.importedHistorian': 'grupos de historización creados (detenidos).',
  'projects.importedHistorianRepointed':
  'grupos de historización que apuntaban a una conexión importada sin contraseña usan ahora la conexión de este equipo a esa misma base:',
  'projects.importedQueries': 'consultas guardadas.',
  'projects.importedFlowNodes': 'nodos añadidos al lienzo de Flujos.',
  'projects.importedDbData': 'En la base:',
  'projects.importedAlarms': 'reglas de alarma',
  'projects.importedRecipes': 'recetas nuevas',
  'projects.importedDbKept': 'filas ya existían',
  'projects.importedRecipeUpdated':
  'recetas y elementos de receta que ya existían se han puesto como vienen en el proyecto, que era más reciente (tags, tipos, límites)',
  'projects.importedDbDifferent':
  'filas de aquí son distintas a las del proyecto y se han dejado como estaban: valores de receta, reglas de alarma, o elementos que aquí se modificaron después (para traer las del fichero: Configuración → Sistema → Migrar datos de la base).',
  'projects.importedFlowsOmitted':
  'Esto de los flujos no se pudo crear:',
  'projects.importedDbFailed':
  'Las alarmas y recetas no se pudieron meter en la base:',
  'projects.importedRecipeLinks':
  'enlaces de widgets a sus recetas, apuntando a las recetas de este equipo.',
  'projects.importedRecipeNotIn':
  'enlaces a recetas se han quedado con el número del fichero porque su receta no entró en la base de aquí: pueden apuntar a otra. Revisa la base de datos y vuelve a importar.',
  'projects.importedRecipeBroken':
  'enlaces apuntaban a una receta o a un elemento que ya no existía en el proyecto de origen: esos widgets se han dejado sin receta.',
  'projects.importedRecipeBase': 'Las recetas se tomaron de la base',
  'projects.importedRecipeBaseSkipped':
  'la que usan los widgets; no se trajeron las de',
  'projects.importedRecipeLeftovers':
  'Estas recetas ya estaban aquí y tienen elementos que el proyecto importado no trae (no se han tocado; si son antiguos, quítalos en Recetas):',
  'projects.importedRecipeOnlyHere':
  'En la base de aquí hay además recetas que este proyecto no trae (no se han tocado; si son de una versión anterior, se borran en Recetas):',
  'projects.importedPerms': 'Permisos del runtime:',
  'projects.importedPermsWidgets': 'widgets ocultos o bloqueados',
  'projects.importedPermsKept':
  'Los permisos que ya estaban configurados aquí se han respetado:',
  'projects.importedGroups': 'carpetas de pantallas recreadas',
  'projects.importedGrouped': 'pantallas colocadas en ellas.',
  'projects.importedPlcs': 'PLC dados de alta desde el fichero.',
  'projects.importedPlcsKept': 'PLC ya estaban aquí y se reutilizan.',
  'projects.importedCatalogs':
  'PLC tomaron el catálogo de variables del fichero (hasta que conecten).',
  'projects.importedWritable': 'tags habilitados para escritura.',
  'projects.importedSelection': 'variables marcadas en Configuración.',
  'projects.importedPlcsOmitted':
  'Estos PLC del fichero no se pudieron dar de alta; sus variables no aparecerán hasta crearlos en Configuración:',
  'projects.delete': 'Eliminar proyecto',
  'projects.cantDeleteMain':
  'El proyecto principal no se puede eliminar: siempre debe existir uno. Puedes vaciarlo.',
  'projects.deleteTitle': 'Eliminar este proyecto',
  'projects.deleteBody1': 'Se va a borrar del servidor el proyecto',
  'projects.deleteBody2': 'con sus',
  'projects.deleteScreens': 'pantallas',
  'projects.deleteBody3': ' y todos sus widgets. Esta acción no se puede deshacer.',
  'projects.deleteTypeName': 'Escribe el nombre del proyecto para confirmar:',
  'projects.deleteConfirm': 'Eliminar proyecto',
  'projects.cancel': 'Cancelar',

  // Pantallas del HMI (pestañas del Diseñador)
  'screens.barLabel': 'Pantallas del HMI',
  'screens.new': 'Pantalla',
  'screens.defaultName': 'Pantalla',
  'screens.copySuffix': '(copia)',
  'screens.duplicate': 'Duplicar',
  'screens.duplicateHint': 'Crear una copia de la pantalla activa, con sus widgets',
  'screens.export': 'Exportar',
  'screens.exportHint':
  'Guardar esta pantalla en un fichero, con sus widgets y los widgets personalizados que use',
  'screens.exported': 'Pantalla descargada:',
  'screens.import': 'Importar',
  'screens.importHint':
  'Crear una pantalla en este proyecto a partir de un fichero exportado. No sobrescribe nada de lo que ya hay.',
  'screens.importedWidgets': 'widgets',
  'screens.importedLinks':
  'secciones se quedaron sin destino porque su pantalla no venía en el fichero; vuelve a elegirla en el Inspector del Menú Lateral.',
  'screens.renameHint': 'Doble clic para renombrar',
  'screens.loading': 'Cargando pantallas…',
  'screens.loadFailed':
  'No se pudieron cargar las pantallas de este proyecto. Comprueba que el servidor responde.',
  'screens.delete': 'Eliminar pantalla',
  'screens.cantDeleteMain':
  'La pantalla principal no se puede eliminar: siempre debe existir una. Puedes vaciarla.',
  'screens.cantDeleteLast':
  'Es la única pantalla del proyecto y no se puede eliminar: un proyecto sin pantallas no se puede usar. Puedes vaciarla, o eliminar el proyecto entero.',
  'screens.deleteTitle': 'Eliminar esta pantalla',
  'screens.deleteBody1': 'Se va a borrar del servidor la pantalla ',
  'screens.deleteBody2':
  ' con todos sus widgets. Esta acción no se puede deshacer.',
  'screens.deleteConfirm': 'Eliminar',
  'screens.cancel': 'Cancelar',

  // ── Grupos de pantallas (fichas de la barra de pestañas) ──
  'groups.new': 'Nuevo grupo',
  'groups.newHint': 'Crear un grupo para juntar varias pantallas',
  'groups.defaultName': 'Grupo',
  'groups.rename': 'Renombrar grupo',
  'groups.renameHint': 'Doble clic para renombrar el grupo',
  'groups.delete': 'Eliminar grupo',
  'groups.cantDeleteFull':
    'Saca primero las pantallas que tiene dentro. Borrar el grupo no borra ninguna pantalla.',
  'groups.deleteTitle': 'Eliminar este grupo',
  'groups.deleteBody1': 'Se va a eliminar el grupo ',
  'groups.deleteBody2':
    '. Está vacío, así que no se pierde ninguna pantalla: solo desaparece la ficha de la barra.',
  'groups.empty': 'Este grupo está vacío. Arrastra pantallas aquí.',
  'groups.dropHere': 'Soltar aquí',
  'groups.dropOut': 'Soltar aquí para sacarla del grupo',
  'groups.screensInside': 'pantallas dentro',
  'groups.none': 'Sin grupo',
  'groups.moveTo': 'Mover a',
  'groups.takeOut': 'Sacar del grupo',
  // ── Crear varias pantallas de una vez ──
  'screens.newOne': 'Una pantalla',
  'screens.newMany': 'Varias pantallas…',
  'screens.howMany': '¿Cuántas?',
  'screens.intoGroup': '¿Dónde?',
  'screens.loose': 'Sueltas en la barra',
  'screens.createMany': 'Crear',
  'screens.maxAtOnce': 'Como mucho 20 de una vez.',
  'screens.createdMany': 'pantallas creadas.',

  // Config
  'config.title': 'Configuración',
  'config.subtitle':
  'Prepare las variables que estarán disponibles en el diseñador',
  'config.save': 'Guardar Configuración',
  'config.variables': 'Variables del PLC',
  'config.selected': 'seleccionadas',
  'config.colName': 'Nombre',
  'config.colType': 'Tipo',
  'config.colValue': 'Valor',
  'config.general': 'Configuración general',
  'config.updateRate': 'Frecuencia de actualización',
  'config.theme': 'Tema',
  'config.themeLight': 'Claro',
  'config.themeDark': 'Oscuro',
  'config.themeAuto': 'Automático',
  'config.language': 'Idioma',
  'config.langEs': 'Español',
  'config.langEn': 'Inglés',
  'config.onlySelected':
  'Solo las variables seleccionadas estarán disponibles en la',
  'config.mainView': 'Vista Principal',
  'config.saved': 'Configuración guardada correctamente',
  'config.selectVar': 'Seleccionar',
  'config.plcConnection': 'Conexión PLC',
  'config.noPlc': 'Sin PLCs conectados — pulse el botón para agregar uno',
  'config.plcOnline': 'Conectado',
  'config.plcOffline': 'Desconectado',
  'config.addPlc': 'Agregar PLC',
  'config.removePlc': 'Eliminar PLC',
  'config.status': 'Estado',
  'config.readMode': 'Modo lectura',

  // Rate options
  'rate.1000': '1 segundo',
  'rate.2000': '2 segundos',
  'rate.5000': '5 segundos',

  // Designer
  'designer.title': 'Diseñador HMI',
  'designer.mainView': 'Vista Principal',
  'designer.live': 'En vivo',
  'designer.widgets': 'widgets',
  'designer.clear': 'Limpiar',
  'designer.dragHere': 'Arrastre widgets aquí',
  'designer.designHint': 'Diseñe su pantalla HMI',

  // Sidebar
  'sidebar.title': 'Widgets',
  'sidebar.hint': 'Arrastre al lienzo',
  'sidebar.uploadZip': 'Cargar widget (.zip)',
  'sidebar.removeWidget': 'Eliminar widget',
  'cat.Básicos': 'Básicos',
  'cat.Indicadores': 'Indicadores',
  'cat.Equipos': 'Equipos',
  'cat.Datos': 'Datos',
  'cat.Recetas': 'Recetas',

  // Inspector
  'insp.title': 'Propiedades',
  'insp.delete': 'Eliminar',
  'insp.identity': 'Identidad',
  'insp.name': 'Nombre',
  'insp.text': 'Texto',
  'insp.binding': 'Vínculo de datos',
  'insp.associatedVar': 'Variable asociada',
  'insp.none': '— Ninguna —',
  'insp.varsAvailable': 'variables disponibles',
  'insp.varsCompatible': 'Compatibles',
  'insp.varsOther': 'No recomendadas para este widget',
  'insp.varsCompatibleCount': 'variables compatibles',
  'insp.widgetAccepts': 'Este widget espera',
  'insp.geometry': 'Geometría',
  'insp.posX': 'Posición X',
  'insp.posY': 'Posición Y',
  'insp.width': 'Ancho',
  'insp.height': 'Alto',
  'insp.rotation': 'Rotación',
  'insp.appearance': 'Apariencia',
  'insp.color': 'Color',
  'insp.bgColor': 'Color de fondo',
  'insp.noBg': 'Sin fondo',
  'insp.borderColor': 'Color de borde',
  'insp.borderRadius': 'Radio de borde',
  'insp.borderWidth': 'Grosor de borde',
  'insp.opacity': 'Opacidad',
  'insp.textSize': 'Tamaño de texto',
  'insp.bold': 'Negrita',
  'insp.align': 'Alineación',
  'insp.alignLeft': 'Izquierda',
  'insp.alignCenter': 'Centro',
  'insp.alignRight': 'Derecha',
  'insp.state': 'Estado',
  'insp.visible': 'Visible',
  'insp.enabled': 'Habilitado',
  'insp.noSelection': 'Sin selección',
  'insp.noSelectionHint':
  'Seleccione un widget del lienzo para editar sus propiedades.'
};

const en: Dict = {
  'login.subtitle': 'Connect to your controller to get started',
  'login.ip': 'PLC IP Address',
  'login.user': 'Username',
  'login.password': 'Password',
  'login.connect': 'Connect',
  'login.connecting': 'Connecting…',
  'login.emulated': 'Emulated environment · No real PLC communication',

  // Login - vendor selection (Siemens / Rexroth)
  'login.vendor': 'PLC brand',
  'login.vendorSiemens': 'Siemens',
  'login.vendorRexroth': 'Rexroth',
  'login.vendorAllenBradley': 'Allen-Bradley',
  'login.vendorAllenBradleyHint': 'ControlLogix · CompactLogix · Micro800 · EtherNet/IP, no credentials',
  'login.slot': 'Processor slot',
  'login.slotHint': '0 on CompactLogix and Micro800; on ControlLogix, the CPU module slot.',
  'login.identify': 'Identify',
  'login.identifying': 'Identifying…',
  'login.vendorSiemensHint': 'S7-1500 · S7-1200 · S7-300/400 · OPC UA or S7comm',
  'login.s7Transport': 'How to connect',
  'login.s7Opcua': 'OPC UA (4840)',
  'login.s7OpcuaHint': 'S7-1500, or S7-1200 with FW ≥ 4.4 and the OPC UA server enabled. Discovers DBs by itself.',
  'login.s7comm': 'S7comm (102)',
  'login.s7commHint': 'S7-1200 without OPC UA, S7-300/400. In TIA: allow PUT/GET on the CPU and DBs without "Optimized block access". Tags are typed by hand.',
  'login.s7Rack': 'Rack',
  'login.s7Slot': 'Slot',
  'login.s7Import': 'PLC variables',
  'login.s7PasteTitle': 'Copy the variables from TIA Portal',
  'login.s7PasteStep1': 'Open the DB in TIA (double-click "Data_block_1").',
  'login.s7PasteStep2': 'Click the first variable, Ctrl+A and Ctrl+C.',
  'login.s7PasteStep3': 'Paste here with Ctrl+V. The app extracts names, types and addresses by itself.',
  'login.s7PastePlaceholder': 'Paste the copied DB rows here…',
  'login.s7PasteRead': 'Read variables',
  'login.s7ImportDrop': 'Or drop here .db files from TIA ("Generate source from blocks")',
  'login.s7ImportHow': 'An S7-1200 cannot tell its variable names over S7comm: they live in the TIA project. That is why they are copied from there; afterwards the app reads them from the PLC on its own.',
  'login.s7Importing': 'Reading variables…',
  'login.s7Manual': 'Type the list by hand',
  'login.s7DbNumber': 'DB no.',
  'login.s7Tags': 'Tags to read (one per line: name;DB;offset;TYPE)',
  'login.s7TagsHint': 'Offsets come from the "Offset" column of the DB in TIA. Types: BOOL (offset with bit, 4.0), INT, DINT, REAL, LREAL, STRING[n], WORD, DWORD, BYTE…',
  'login.needTags': 'Upload the TIA .db files (or type the list by hand) and tick at least one variable.',
  'login.vendorRexrothHint': 'ctrlX CORE · Data Layer (HTTPS) · Username and password',
  'login.app': 'Application',
  'login.program': 'Program',
  'login.search': 'Search',
  'login.searching': 'Searching…',
  'login.selectApp': 'Select an application…',
  'login.selectProgram': 'Select a program…',
  'login.appsFound': 'application(s) found',
  'login.programsFound': 'program(s) found',
  'login.needCreds': 'Enter IP, username and password to search.',
  'login.needProgram': 'Select a program before connecting.',
  'login.searchHint': 'Press Search to list what is published on the PLC.',
  'login.connectError': 'Could not add the PLC.',

  // ── Psi Core access (Login / Sign-up screen) ─────────────────
  'auth.brandTagline':
  'Monitoring, historization and screen design for your PLCs, all in one place.',
  'auth.feat1Title': 'Live data',
  'auth.feat1Desc': 'OPC UA polling broadcast over WebSocket, no page reloads.',
  'auth.feat2Title': 'Historization',
  'auth.feat2Desc': 'Store every change in MySQL, PostgreSQL or SQL Server.',
  'auth.feat3Title': 'Multi-vendor',
  'auth.feat3Desc': 'Siemens S7-1500 and Bosch Rexroth ctrlX CORE side by side.',

  'auth.tabsLabel': 'Sign in or create an account',
  'auth.tabLogin': 'Sign in',
  'auth.tabSignup': 'Create account',
  'auth.loginTitle': 'Welcome back',
  'auth.loginSubtitle': 'Enter your credentials to continue.',
  'auth.signupTitle': 'Create an account',
  'auth.signupSubtitle': 'Fill in the details for the new user.',

  'auth.user': 'Username',
  'auth.userPlaceholder': 'operator01',
  'auth.email': 'Email',
  'auth.emailHint': 'Optional. Used for password recovery.',
  'auth.password': 'Password',
  'auth.confirm': 'Confirm password',
  'auth.category': 'Category',
  'auth.status': 'Status',
  'auth.accessLegend': 'Account permissions',
  'auth.algoNote':
  'The hashing algorithm is chosen by the server on save. Passwords are never stored in plain text.',

  'auth.showPass': 'Show password',
  'auth.hidePass': 'Hide password',
  'auth.remember': 'Keep me signed in',
  'auth.forgot': 'Forgot your password?',
  'auth.enterBtn': 'Sign in',
  'auth.entering': 'Signing in…',
  'auth.createBtn': 'Create account',
  'auth.creating': 'Creating…',
  'auth.noAccount': "Don't have an account?",
  'auth.haveAccount': 'Already have an account?',

  'auth.strength0': 'Weak password',
  'auth.strength1': 'Fair password',
  'auth.strength2': 'Good password',
  'auth.strength3': 'Strong password',

  'auth.errUserRequired': 'Enter your username.',
  'auth.errUserShort': 'Username needs at least 3 characters.',
  'auth.errUserLong': 'Username cannot exceed 80 characters.',
  'auth.errPassRequired': 'Enter your password.',
  'auth.errPassShort': 'Password needs at least 8 characters.',
  'auth.errConfirmRequired': 'Repeat the password.',
  'auth.errConfirmMismatch': 'Passwords do not match.',
  'auth.errMailInvalid': 'That email address is not valid.',
  'auth.errMailLong': 'Email cannot exceed 160 characters.',

  'auth.checking': 'Checking system status…',
  'auth.noBackend':
  'Cannot reach the server. Check that the backend is running.',
  'auth.noDbTitle': 'No accounts database',
  'auth.noDbBody':
  'Accounts live in the "usuarios" table of a database, and none is connected yet. Register the connection and run the schema script before creating the first account.',
  'auth.firstAccountTitle': 'First account on the system',
  'auth.firstAccountBody':
  'No account exists yet. This one is created as Supervisor — an initial administrator is required — and from then on only a Supervisor can create the rest.',
  'auth.categoryLocked': 'The first account is always Supervisor.',
  'auth.signupClosedTitle': 'Sign-up is closed',
  'auth.signupClosedBody':
  'At least one account already exists. New ones are created by a Supervisor from user management, so nobody signs themselves up with permissions they should not have.',

  'auth.dbPicker': 'Database',
  'auth.dbPickerHint':
  'Each database has its own accounts: one created here does not exist in the others. The last one you signed in with is remembered.',
  'auth.dbPickerOffline':
  'That database is not responding right now. Signing in will fail until it is back.',
  'auth.dbLabel': 'Accounts in',
  'auth.dbChange': 'Change',
  'auth.dbOnline': 'connected',
  'auth.dbOffline': 'offline',
  'auth.dbGone': 'no longer exists',
  'auth.dbNoServer': 'server not responding',
  'auth.dbBadCreds': 'credentials rejected',
  'auth.dbGoneHint':
  'That database is no longer on the server: the connection is still saved, but the database was dropped or never created. You can create it again from here.',
  'auth.dbNotFixed':
  'PLC_AUTH_DB_ID is not set in .env: the first connection in the list is being used. Pin it so it cannot change when another database is added.',
  'auth.dbUnknown': 'undetermined',

  'auth.forgotTitle': 'Recover access',
  'auth.forgotBody':
  'There is no email reset: on a plant HMI that path is one more way in. Ask a Supervisor to set a new password for you; doing so closes all your open sessions.',
  'auth.forgotClose': 'Got it',

  'auth.rememberHint':
  'Unchecked, the session ends when you close the tab. Leave it unchecked on shared machines.',

  'auth.devShortcut':
  'Dev shortcut enabled: the button goes straight through without validating anything. Set ATAJO_DEV to false in Login.tsx to test the form.',

  'menu.connectedTo': 'Connected to',
  'menu.logout': 'Log out',
  'menu.title': 'What would you like to do?',
  'menu.subtitle': 'Select a module to continue',
  'menu.configTitle': 'Settings',
  'menu.configDesc': 'Prepare PLC variables and general system settings.',
  'menu.mainTitle': 'Main View',
  'menu.mainDesc': 'Design your HMI screen with widgets and live data.',
  'menu.open': 'Open',


  // HMI projects (the level that groups screens)
  'projects.title': 'Projects',
  'projects.new': 'New project',
  'projects.defaultName': 'Project',
  'projects.none': 'No project',
  'projects.loading': 'Loading projects…',
  'projects.switchHint': 'Switch project. Each project has its own screens.',
  'projects.rename': 'Rename project',
  'projects.export': 'Export project to a file',
  'projects.exported': 'Project downloaded:',
  'projects.import': 'Import',
  'projects.importHint':
  'Create a project from an exported file. Nothing already here is overwritten.',
  'projects.importedScreens': 'screens imported',
  'projects.importedRenamed':
  'screens were renamed because their internal name was taken.',
  'projects.importedWidgets': 'custom widgets added or updated.',
  'projects.importedWidgetsKept':
  'custom widgets were already here, identical.',
  'projects.importedConstants': 'faceplate constants created.',
  'projects.importedConstantsConflict':
  'These faceplate constants could not be created:',
  'projects.importedCategories': 'custom palette categories recreated',
  'projects.importedCategorized': 'widgets placed in their category.',
  'projects.importedAccounts': 'new accounts',
  'projects.importedMissing':
  'The project uses custom widgets that were not in the file and are not on this machine; they will show as empty boxes:',
  'projects.importedVars': 'internal variables created.',
  'projects.importedVarsKept':
  'internal variables already existed here and were kept as they are.',
  'projects.importedVarsConflict':
  'Careful: these internal variables exist here with a DIFFERENT type, so the widgets bound to them will show something that does not fit:',
  'projects.importedDbs':
  'database connections added (disabled and without password: set it and test it under Databases).',
  'projects.importedHistorian': 'historian groups created (stopped).',
  'projects.importedHistorianRepointed':
  'historian groups that pointed to an imported connection without a password now use this machine\'s connection to that same database:',
  'projects.importedQueries': 'saved queries.',
  'projects.importedFlowNodes': 'nodes added to the Flows canvas.',
  'projects.importedDbData': 'In the database:',
  'projects.importedAlarms': 'alarm rules',
  'projects.importedRecipes': 'new recipes',
  'projects.importedDbKept': 'rows already existed',
  'projects.importedRecipeUpdated':
  'existing recipes and recipe elements were updated to match the project, which was newer (tags, types, limits)',
  'projects.importedDbDifferent':
  'rows here differ from the project and were left as they are: recipe values, alarm rules, or elements modified here later (to bring the file\'s: Settings → System → Migrate database data).',
  'projects.importedFlowsOmitted':
  'These flow items could not be created:',
  'projects.importedDbFailed':
  'Alarms and recipes could not be written to the database:',
  'projects.importedRecipeLinks':
  'widget links to their recipes, now pointing at the recipes on this machine.',
  'projects.importedRecipeNotIn':
  'recipe links kept the number from the file because their recipe did not make it into the database here: they may point at a different one. Check the database and import again.',
  'projects.importedRecipeBroken':
  'links pointed at a recipe or element that no longer existed in the source project: those widgets were left without a recipe.',
  'projects.importedRecipeBase': 'Recipes were taken from database',
  'projects.importedRecipeBaseSkipped':
  'the one the widgets use; these were not brought in:',
  'projects.importedRecipeLeftovers':
  'These recipes already existed here and have elements the imported project does not bring (left untouched; if they are old, remove them under Recipes):',
  'projects.importedRecipeOnlyHere':
  'The database here also has recipes this project does not bring (left untouched; if they are from an earlier version, delete them under Recipes):',
  'projects.importedPerms': 'Runtime permissions:',
  'projects.importedPermsWidgets': 'hidden or locked widgets',
  'projects.importedPermsKept':
  'Permissions already configured here were kept:',
  'projects.importedGroups': 'screen folders recreated',
  'projects.importedGrouped': 'screens placed in them.',
  'projects.importedPlcs': 'PLCs added from the file.',
  'projects.importedPlcsKept': 'PLCs were already here and are reused.',
  'projects.importedCatalogs':
  'PLCs took the variable catalog from the file (until they connect).',
  'projects.importedWritable': 'tags enabled for writing.',
  'projects.importedSelection': 'variables checked in Configuration.',
  'projects.importedPlcsOmitted':
  'These PLCs from the file could not be added; their variables will not appear until you create them in Configuration:',
  'projects.delete': 'Delete project',
  'projects.cantDeleteMain':
  'The main project cannot be deleted: there must always be one. You can empty it instead.',
  'projects.deleteTitle': 'Delete this project',
  'projects.deleteBody1': 'The project',
  'projects.deleteBody2': 'and its',
  'projects.deleteScreens': 'screens',
  'projects.deleteBody3': ' will be removed from the server, widgets included. This cannot be undone.',
  'projects.deleteTypeName': 'Type the project name to confirm:',
  'projects.deleteConfirm': 'Delete project',
  'projects.cancel': 'Cancel',

  // HMI screens (Designer tabs)
  'screens.barLabel': 'HMI screens',
  'screens.new': 'Screen',
  'screens.defaultName': 'Screen',
  'screens.copySuffix': '(copy)',
  'screens.duplicate': 'Duplicate',
  'screens.duplicateHint': 'Create a copy of the active screen, widgets included',
  'screens.export': 'Export',
  'screens.exportHint':
  'Save this screen to a file, with its widgets and any custom widgets it uses',
  'screens.exported': 'Screen downloaded:',
  'screens.import': 'Import',
  'screens.importHint':
  'Create a screen in this project from an exported file. Nothing already here is overwritten.',
  'screens.importedWidgets': 'widgets',
  'screens.importedLinks':
  'sections lost their target because their screen was not in the file; pick it again in the Side Menu inspector.',
  'screens.renameHint': 'Double-click to rename',
  'screens.loading': 'Loading screens…',
  'screens.loadFailed':
  'Could not load this project\u2019s screens. Check that the server is responding.',
  'screens.delete': 'Delete screen',
  'screens.cantDeleteMain':
  'The main screen cannot be deleted: there must always be one. You can empty it instead.',
  'screens.cantDeleteLast':
  'This is the project\u2019s only screen and cannot be deleted: a project with no screens is unusable. Empty it, or delete the whole project.',
  'screens.deleteTitle': 'Delete this screen',
  'screens.deleteBody1': 'The screen ',
  'screens.deleteBody2':
  ' and all its widgets will be removed from the server. This cannot be undone.',
  'screens.deleteConfirm': 'Delete',
  'screens.cancel': 'Cancel',

  // ── Screen groups (tabs bar chips) ──
  'groups.new': 'New group',
  'groups.newHint': 'Create a group to hold several screens',
  'groups.defaultName': 'Group',
  'groups.rename': 'Rename group',
  'groups.renameHint': 'Double-click to rename the group',
  'groups.delete': 'Delete group',
  'groups.cantDeleteFull':
    'Take the screens out first. Deleting the group deletes no screens.',
  'groups.deleteTitle': 'Delete this group',
  'groups.deleteBody1': 'The group ',
  'groups.deleteBody2':
    ' will be removed. It is empty, so no screen is lost: only the chip disappears from the bar.',
  'groups.empty': 'This group is empty. Drag screens here.',
  'groups.dropHere': 'Drop here',
  'groups.dropOut': 'Drop here to take it out of the group',
  'groups.screensInside': 'screens inside',
  'groups.none': 'No group',
  'groups.moveTo': 'Move to',
  'groups.takeOut': 'Take out of the group',
  // ── Create several screens at once ──
  'screens.newOne': 'One screen',
  'screens.newMany': 'Several screens…',
  'screens.howMany': 'How many?',
  'screens.intoGroup': 'Where?',
  'screens.loose': 'Loose in the bar',
  'screens.createMany': 'Create',
  'screens.maxAtOnce': 'At most 20 at a time.',
  'screens.createdMany': 'screens created.',

  'config.title': 'Settings',
  'config.subtitle':
  'Prepare the variables that will be available in the designer',
  'config.save': 'Save Settings',
  'config.variables': 'PLC Variables',
  'config.selected': 'selected',
  'config.colName': 'Name',
  'config.colType': 'Type',
  'config.colValue': 'Value',
  'config.general': 'General settings',
  'config.updateRate': 'Update rate',
  'config.theme': 'Theme',
  'config.themeLight': 'Light',
  'config.themeDark': 'Dark',
  'config.themeAuto': 'System',
  'config.language': 'Language',
  'config.langEs': 'Spanish',
  'config.langEn': 'English',
  'config.onlySelected': 'Only selected variables will be available in the',
  'config.mainView': 'Main View',
  'config.saved': 'Settings saved successfully',
  'config.selectVar': 'Select',
  'config.plcConnection': 'PLC Connection',
  'config.noPlc': 'No PLCs connected — click the button to add one',
  'config.plcOnline': 'Online',
  'config.plcOffline': 'Offline',
  'config.addPlc': 'Add PLC',
  'config.removePlc': 'Remove PLC',
  'config.status': 'Status',
  'config.readMode': 'Read mode',

  'rate.1000': '1 second',
  'rate.2000': '2 seconds',
  'rate.5000': '5 seconds',

  'designer.title': 'HMI Designer',
  'designer.mainView': 'Main View',
  'designer.live': 'Live',
  'designer.widgets': 'widgets',
  'designer.clear': 'Clear',
  'designer.dragHere': 'Drag widgets here',
  'designer.designHint': 'Design your HMI screen',

  'sidebar.title': 'Widgets',
  'sidebar.hint': 'Drag onto the canvas',
  'sidebar.uploadZip': 'Upload widget (.zip)',
  'sidebar.removeWidget': 'Remove widget',
  'cat.Básicos': 'Basic',
  'cat.Indicadores': 'Indicators',
  'cat.Equipos': 'Equipment',
  'cat.Datos': 'Data',
  'cat.Recetas': 'Recipes',

  'insp.title': 'Properties',
  'insp.delete': 'Delete',
  'insp.identity': 'Identity',
  'insp.name': 'Name',
  'insp.text': 'Text',
  'insp.binding': 'Data binding',
  'insp.associatedVar': 'Associated variable',
  'insp.none': '— None —',
  'insp.varsAvailable': 'variables available',
  'insp.varsCompatible': 'Compatible',
  'insp.varsOther': 'Not recommended for this widget',
  'insp.varsCompatibleCount': 'compatible variables',
  'insp.widgetAccepts': 'This widget expects',
  'insp.geometry': 'Geometry',
  'insp.posX': 'Position X',
  'insp.posY': 'Position Y',
  'insp.width': 'Width',
  'insp.height': 'Height',
  'insp.rotation': 'Rotation',
  'insp.appearance': 'Appearance',
  'insp.color': 'Color',
  'insp.bgColor': 'Background color',
  'insp.noBg': 'No background',
  'insp.borderColor': 'Border color',
  'insp.borderRadius': 'Border radius',
  'insp.borderWidth': 'Border width',
  'insp.opacity': 'Opacity',
  'insp.textSize': 'Text size',
  'insp.bold': 'Bold',
  'insp.align': 'Alignment',
  'insp.alignLeft': 'Left',
  'insp.alignCenter': 'Center',
  'insp.alignRight': 'Right',
  'insp.state': 'State',
  'insp.visible': 'Visible',
  'insp.enabled': 'Enabled',
  'insp.noSelection': 'No selection',
  'insp.noSelectionHint':
  'Select a widget on the canvas to edit its properties.'
};

const dictionaries: Record<Language, Dict> = { es, en };

// Widget display labels per language (stored widget names are not translated).
const widgetLabels: Record<Language, Record<WidgetKind, string>> = {
  es: {
    text: 'Texto',
    button: 'Botón',
    rectangle: 'Rectángulo',
    circle: 'Círculo',
    line: 'Línea',
    tank: 'Tanque',
    led: 'Indicador LED',
    gaugeCircular: 'Medidor Circular',
    gaugeLinear: 'Medidor Lineal',
    progress: 'Barra de Progreso',
    switch: 'Switch',
    lamp: 'Lámpara',
    motor: 'Motor',
    pump: 'Bomba',
    valve: 'Válvula',
    sensor: 'Sensor',
    chart: 'Gráfico',
    image: 'Imagen'
  },
  en: {
    text: 'Text',
    button: 'Button',
    rectangle: 'Rectangle',
    circle: 'Circle',
    line: 'Line',
    tank: 'Tank',
    led: 'LED Indicator',
    gaugeCircular: 'Circular Gauge',
    gaugeLinear: 'Linear Gauge',
    progress: 'Progress Bar',
    switch: 'Switch',
    lamp: 'Lamp',
    motor: 'Motor',
    pump: 'Pump',
    valve: 'Valve',
    sensor: 'Sensor',
    chart: 'Chart',
    image: 'Image'
  }
};

export type TFn = (key: string) => string;

export const createTranslator =
(lang: Language): TFn =>
(key: string) =>
dictionaries[lang][key] ?? dictionaries.es[key] ?? key;

export const widgetLabel = (lang: Language, kind: WidgetKind): string =>
widgetLabels[lang][kind];