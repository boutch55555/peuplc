// Live dashboard client.
//
// Talks to /sse/feed (Server-Sent Events) for live updates. Falls back to
// polling /api/streams when SSE drops or is unsupported.

(() => {
  "use strict";

  // Global fetch interceptor: if the admin session expires mid-tab,
  // every API call would otherwise return 401 silently and the UI
  // would just look "stuck". Bounce the user back to /admin/login with
  // the current admin URL preserved so post-login they land where they
  // were. Same-origin only — we don't want to interfere with external
  // assets (esp-web-tools CDN, etc.).
  const _origFetch = window.fetch.bind(window);
  window.fetch = async function authedFetch(input, init) {
    const resp = await _origFetch(input, init);
    if (resp.status === 401) {
      const here = encodeURIComponent(
        window.location.pathname + window.location.search,
      );
      // Avoid infinite redirect loops if we're already on the login page.
      if (!window.location.pathname.startsWith("/admin/login")) {
        window.location.replace("/admin/login?next=" + here);
      }
    }
    return resp;
  };

  // ---- i18n ---------------------------------------------------------------
  // Two-language UI (FR / EN). Static markup is tagged with data-i18n*
  // attributes; dynamic strings built in JS go through t(). The chosen
  // language persists in localStorage and is applied on load + on switch.

  const I18N = {
    fr: {
      "topbar.espBtn": "Gestion des ESP",
      "topbar.espBtn.title": "Gérer les ESP32-CAM",
      "topbar.total": "total :",
      "topbar.logout": "Déconnexion",
      "topbar.logout.title": "Se déconnecter de la session admin",
      "conn.connecting": "connexion…",
      "conn.connected": "connecté",
      "conn.disconnected": "déconnecté",
      "sites.title": "Sites",
      "sites.subtitle": "occupation temps réel",
      "sites.new": "+ Site",
      "sites.empty": "Aucun site configuré. Clique « + Site » pour grouper des entrées et fixer une capacité.",
      "sites.edit.title": "Configurer",
      "sites.uncapped": "sans plafond",
      "streams.title": "Entrées",
      "streams.subtitle": "activer / désactiver une entrée sans redémarrage",
      "streams.activeCount": "Entrées actives",
      "streams.activeCount.title": "Nombre d'entrées actives (entrance1..N)",
      "ticker.title": "Derniers passages",
      "ticker.subtitle": "temps réel",
      "card.net": "net (entrées − sorties)",
      "card.tracks": "{n} tracks actifs",
      "card.waiting": "En attente du flux — cam à connecter / configurer.",
      "card.config": "Config",
      "card.diag": "Diag",
      "card.diag.title": "Détails de détection (mask, blobs, FPS)",
      "card.drag": "Glisser pour réordonner",
      "time.now": "à l'instant",
      "time.ago": "il y a {age}",
      "common.apply": "Appliquer",
      "common.cancel": "Annuler",
      "common.save": "Enregistrer",
      "common.close": "Fermer",
      "common.delete": "Supprimer",
      "common.disabled": "désactivé",
      "common.failed": "Échec : {e}",
      "common.saving": "Enregistrement…",
      "common.saved": "Enregistré.",
      "common.failedShort": "échec",
      "cal.title": "Config —",
      "cal.canvas.alt": "snapshot du flux",
      "cal.hint": "Clique 2 points pour la <em>tripwire</em> (jaune <strong>P1</strong> puis bleu <strong>P2</strong>). Re-clique pour recommencer.",
      "cal.hint2": "Le demi-plan jaune = côté A, le bleu = côté B. Choisis dans « Côté intérieur » lequel des deux est dedans (★).",
      "cal.name": "Nom de l'entrée",
      "cal.name.ph": "ex : Porte Nord (vide = entrance1)",
      "cal.name.hint1": "Nom affiché dans le dashboard. L'identifiant technique",
      "cal.name.hint2": "ne change pas.",
      "cal.labelA": "Label A · côté ?",
      "cal.labelB": "Label B · côté ?",
      "cal.margin": "Marge (px)",
      "cal.method": "Méthode",
      "cal.method.motion": "motion (rapide, fond fixe)",
      "cal.method.hybrid": "hybrid (motion + YOLO sur groupes)",
      "cal.method.yolo": "yolo (full-frame, plus coûteux)",
      "cal.inside": "Côté « intérieur du site »",
      "cal.inside.none": "— aucun (hors site) —",
      "cal.mac": "MAC source (ESP32-CAM)",
      "cal.mac.none": "— aucun (stream téléphone) —",
      "cal.mac.manual": "saisir manuellement…",
      "cal.mac.hint": "Choisis un ESP enregistré (il s'enregistre tout seul dès qu'il se connecte) ou saisis une MAC à la main. Vide = stream téléphone.",
      "cal.height": "Hauteur de la caméra",
      "cal.height.disable": "désactiver",
      "cal.height.disable.title": "Désactiver l'autotune et revenir aux valeurs YAML",
      "cal.height.hint": "Un seul curseur ajuste min/max d'aire, morphologie, scale et seuils hybride pour cette caméra. Glisser-déposer met à jour l'aperçu en direct ; sauvegarder applique au worker.",
      "cal.height.preview": "Aperçu autotune apparaît ici",
      "cal.status.loadErr": "Erreur de chargement du config : {e}",
      "cal.status.placePoints": "Place les deux points avant d'enregistrer.",
      "cal.status.noConfig": "Config courante introuvable.",
      "cal.status.badMac": "MAC invalide : 12 caractères hex requis (ou laisse vide).",
      "cal.status.saving": "Enregistrement…",
      "cal.status.saved": "Enregistré. Worker se reconfigure (~2-3 s)…",
      "cal.advanced": "Réglages avancés (tuning)",
      "tune.autotuneNote": "Réglages motion/hybrid ignorés : l'autotune par hauteur est actif.",
      "tune.group.camera": "Caméra ESP32 (appliqué au boot/reconnexion)",
      "tune.camera.framesize": "Résolution",
      "tune.camera.target_fps": "FPS cible",
      "tune.camera.jpeg_quality": "Qualité JPEG (10=meilleure … 63=pire)",
      "tune.group.yolo": "Détection YOLO",
      "tune.group.motion": "Motion (soustraction de fond)",
      "tune.group.hybrid": "Hybrid (motion → YOLO)",
      "tune.group.count": "Comptage",
      "tune.group.adv": "Avancé",
      "tune.opt.centroid": "centroïde",
      "tune.opt.bottom": "point au sol (pieds)",
      "tune.opt.QVGA": "QVGA (320×240)",
      "tune.opt.VGA": "VGA (640×480)",
      "tune.opt.SVGA": "SVGA (800×600)",
      "tune.opt.XGA": "XGA (1024×768)",
      "tune.opt.HD": "HD (1280×720)",
      "tune.opt.UXGA": "UXGA (1600×1200)",
      "tune.yolo.model": "Modèle",
      "tune.yolo.conf": "Confiance min",
      "tune.yolo.iou": "IoU (NMS)",
      "tune.yolo.imgsz": "Taille d'inférence (imgsz)",
      "tune.yolo.half": "Demi-précision (FP16)",
      "tune.yolo.device": "Device (0 / cpu)",
      "tune.motion.min_area": "Aire min (px²)",
      "tune.motion.max_area": "Aire max (px²)",
      "tune.motion.history": "Historique BGS (frames)",
      "tune.motion.var_threshold": "Seuil de variance",
      "tune.motion.match_dist": "Distance d'association (px)",
      "tune.motion.min_hits": "Hits min (confirmation)",
      "tune.motion.min_iou": "IoU min (association)",
      "tune.motion.morph_open_px": "Morpho. ouverture (px)",
      "tune.motion.morph_close_px": "Morpho. fermeture (px)",
      "tune.motion.morph_close_iter": "Morpho. fermeture (itér.)",
      "tune.motion.process_scale": "Échelle de traitement",
      "tune.motion.low_light_mode": "Mode basse luminosité",
      "tune.motion.low_light_threshold": "Seuil basse luminosité",
      "tune.motion.low_light_target": "Luminance cible",
      "tune.motion.low_light_max_gamma": "Gamma maximal",
      "tune.motion.illumination_guard": "Filtre changement d’éclairage",
      "tune.motion.illumination_change_threshold": "Seuil changement d’éclairage",
      "tune.motion.max_foreground_ratio": "Ratio avant rejet global",
      "tune.motion.split_oversized": "Scinder les groupes fusionnés (expérimental)",
      "tune.hybrid.ambiguous_area_px": "Aire ambiguë (px²)",
      "tune.hybrid.ambiguous_aspect": "Ratio ambigu (l/h)",
      "tune.hybrid.crop_padding_px": "Marge de crop (px)",
      "tune.hybrid.yolo_conf": "Confiance YOLO (crop)",
      "tune.hybrid.yolo_imgsz": "imgsz YOLO (crop)",
      "tune.hybrid.fallback_to_motion": "Repli sur motion",
      "tune.point_strategy": "Point suivi",
      "tune.every_n": "Traiter 1 frame sur N",
      "tune.rtsp_url": "URL RTSP (override)",
      "site.title": "Site —",
      "site.modal.new": "nouveau",
      "site.key": "Clé (identifiant, minuscules / chiffres / « _- »)",
      "site.key.ph": "ex : scene-principale",
      "site.label": "Étiquette (affichage)",
      "site.label.ph": "ex : Scène principale",
      "site.capacity": "Capacité max (0 = sans plafond)",
      "site.streams.legend": "Entrées comprises dans ce site",
      "site.streams.hint": "Coche les entrées qui contribuent à l'occupation. Seules les entrées dont le côté « intérieur » est défini (via <em>Config</em>) sont éligibles.",
      "site.streams.empty": "Aucune entrée configurée.",
      "site.reset": "Reset à 0",
      "site.calibrateInside": "calibrer inside_label",
      "site.status.catalogErr": "Erreur de chargement du catalogue : {e}",
      "site.status.loadErr": "Erreur de chargement : {e}",
      "site.status.badKey": "Clé invalide : minuscules / chiffres / « _- » seulement.",
      "site.status.deleted": "Supprimé.",
      "site.status.resetting": "Reset…",
      "site.status.deleting": "Suppression…",
      "site.status.resetDone": "Compteur reset à 0 (open_at_unix={ts}).",
      "site.confirm.delete": "Supprimer le site « {key} » ? L'historique des events est conservé.",
      "site.confirm.reset": "Reset l'occupation de « {key} » à 0 ? L'historique des events est conservé.",
      "esp.title": "Gestion des ESP32-CAM",
      "esp.intro": "Branche un ESP32-CAM en USB, configure les paramètres réseau ci-dessous, puis utilise les deux boutons en bas pour le flasher et le provisionner. La MAC du cam est son identifiant — assigne-la à une entrée dans <em>Config → champ MAC</em>.<br /><span class=\"muted small\">Nécessite Chrome ou Edge (Web Serial / Web USB). Sur Linux : ajoute ton utilisateur au groupe <code>dialout</code> pour l'accès au port série.</span>",
      "esp.net.legend": "Paramètres réseau (poussés à tous les nouveaux ESP)",
      "esp.ssid": "Wi-Fi SSID",
      "esp.pass": "Wi-Fi mot de passe",
      "esp.pass.ph": "(laisser vide pour conserver)",
      "esp.pass.ph.set": "(défini — laisser vide pour conserver)",
      "esp.pass.ph.unset": "(non défini)",
      "esp.host": "DNS / IP du serveur d'ingest",
      "esp.host.ph": "peuplc.local ou 192.168.1.10",
      "esp.port": "Port d'ingest",
      "esp.token": "Token d'ingest",
      "esp.token.rotate": "Régénérer",
      "esp.token.rotate.title": "Régénérer le token (les ESPs devront être re-provisionnés)",
      "esp.token.hint": "Géré automatiquement : le dashboard génère un token aléatoire au premier démarrage et le persiste dans <code>config/ingest_token</code>. <code>cam-ingest</code> le lit depuis ce fichier. Pour rouler ton propre token, mets <code>PEUPLC_INGEST_TOKEN</code> dans <code>.env</code>.",
      "esp.token.configured": "configuré",
      "esp.token.absent": "absent",
      "esp.flash.legend": "Flashage et provisioning (Web Serial)",
      "esp.flash.btn": "Flasher le firmware",
      "esp.flash.notReady": "Firmware pas encore compilé. Lance firmware/esp32-cam/build.sh puis rouvre.",
      "esp.host.ph.auto": "auto : {host}",
      "esp.step1": "Branche l'ESP32-CAM en USB (CP2102 ou CH340).",
      "esp.step2": "Sur AI-Thinker : maintiens <strong>IO0</strong> à <strong>GND</strong> et appuie sur <strong>RST</strong> pour entrer en mode flash. Relâche après le clic « Flasher ».",
      "esp.step3": "Clique <strong>Flasher</strong>, sélectionne le port série, attends « All done ».",
      "esp.step4": "Clique <strong>Provisionner</strong>, re-sélectionne le port. Le reset en mode normal est automatique (pas besoin de toucher à RST).",
      "esp.step5": "L'ESP s'enregistre tout seul dès qu'il se connecte — assigne sa MAC à une entrée via <em>Config → MAC source</em>.",
      "esp.provision": "Provisionner Wi-Fi + serveur",
      "esp.log": "journal",
      "esp.log.clear": "Effacer",
      "esp.reg.legend": "ESP enregistrés (auto)",
      "esp.reg.hint": "Chaque ESP qui se connecte à <code>cam-ingest</code> s'enregistre ici automatiquement (même non assigné). Assigne-le à une entrée via <em>Config → MAC source</em>, ou supprime-le de la liste.",
      "esp.reg.empty": "Aucun ESP ne s'est connecté pour l'instant. Flashe et provisionne un cam : il apparaîtra ici dès sa première connexion.",
      "esp.reg.unassigned": "non assigné",
      "esp.assigned.legend": "Caméras assignées",
      "esp.assigned.hint": "Entrées ayant un <code>source_mac</code> configuré (édité via <em>Config</em> de chaque entrée).",
      "esp.assigned.empty": "Aucune caméra liée pour l'instant.",
      "esp.status.saving": "Enregistrement…",
      "esp.status.saved": "Enregistré.",
      "esp.status.rotating": "Régénération du token…",
      "esp.status.rotated": "Token régénéré. À re-provisionner : {affected}.",
      "esp.status.rotateFail": "Échec rotation : {e}",
      "esp.log.rotated": "Token régénéré. Streams affectés : {affected}",
      "esp.log.rotateHint": "→ docker compose restart cam-ingest",
      "esp.log.deleteFail": "Échec suppression {mac} : {e}",
      "esp.log.espFail": "Échec /api/esp : {e}",
      "esp.log.flashDone": "Flash terminé. Clique « Provisionner » (le reset est automatique).",
      "esp.log.flashFail": "Flash a échoué : {m}",
      "esp.log.flashErrUnknown": "erreur inconnue",
      "esp.log.webtoolsFail": "Impossible de charger esp-web-tools : {m}",
      "esp.log.configIncompleteMissing": "config incomplète : manque {missing}",
      "esp.log.configIncomplete": "config incomplète : voir paramètres",
      "esp.log.scriptFail": "Impossible de récupérer le script : {e}",
      "esp.log.noPort": "Aucun port sélectionné.",
      "esp.log.requestPortFail": "Échec requestPort : {e}",
      "esp.log.portOpen": "Port série ouvert (115200 8N1).",
      "esp.log.resetRun": "Reset en mode run (IO0 haut, EN pulsé).",
      "esp.log.provSent": "Provisioning envoyé. Le cam devrait redémarrer et se connecter.",
      "esp.log.provFail": "Échec provisioning : {e}",
      "esp.log.serialUnavailable": "navigator.serial indisponible. Utilise Chrome ou Edge (Web Serial).",
      "esp.log.setSignalsUnsupported": "setSignals non supporté ({e}) ; appuie sur RST manuellement si le provisioning échoue.",
      "esp.confirm.rotate": "Régénérer le token va invalider les ESPs déjà flashés et nécessite un redémarrage de cam-ingest. Continuer ?",
      "esp.affected.none": "aucun",
      "diag.title": "Diagnostic —",
      "diag.help": "Rouge = mask de mouvement. Vert = blob normal, jaune = blob ambigu (déclenche YOLO en hybrid), cyan = sous-détection YOLO. Tuner ensuite <em>min_area / max_area / ambiguous_area</em> dans <code>streams.yaml</code>.",
      "diag.method": "Méthode",
      "diag.fps": "FPS",
      "diag.res": "Résolution",
      "diag.blobs": "Blobs",
      "diag.ambig": "Ambigus",
      "diag.yolo": "YOLO calls / yields",
      "diag.thresholds": "Seuils actuels",
      "diag.bloblist": "Blobs détaillés",
      "diag.area": "Aire",
      "diag.waiting": "en attente du worker…",
      "diag.connecting": "connexion…",
      "diag.live": "live (mise à jour {time})",
      "diag.waitingReason": "en attente : {reason}",
      "diag.pollErr": "erreur de poll : {e}",
      "dir.right": "droite",
      "dir.left": "gauche",
      "dir.down": "bas",
      "dir.up": "haut",
    },
    en: {
      "topbar.espBtn": "ESP management",
      "topbar.espBtn.title": "Manage ESP32-CAMs",
      "topbar.total": "total:",
      "topbar.logout": "Log out",
      "topbar.logout.title": "Sign out of the admin session",
      "conn.connecting": "connecting…",
      "conn.connected": "connected",
      "conn.disconnected": "disconnected",
      "sites.title": "Sites",
      "sites.subtitle": "live occupancy",
      "sites.new": "+ Site",
      "sites.empty": "No site configured. Click “+ Site” to group entrances and set a capacity.",
      "sites.edit.title": "Configure",
      "sites.uncapped": "no cap",
      "streams.title": "Entrances",
      "streams.subtitle": "enable / disable an entrance without a restart",
      "streams.activeCount": "Active entrances",
      "streams.activeCount.title": "Number of active entrances (entrance1..N)",
      "ticker.title": "Latest crossings",
      "ticker.subtitle": "live",
      "card.net": "net (in − out)",
      "card.tracks": "{n} active tracks",
      "card.waiting": "Waiting for stream — camera to connect / configure.",
      "card.config": "Config",
      "card.diag": "Diag",
      "card.diag.title": "Detection details (mask, blobs, FPS)",
      "card.drag": "Drag to reorder",
      "time.now": "just now",
      "time.ago": "{age} ago",
      "common.apply": "Apply",
      "common.cancel": "Cancel",
      "common.save": "Save",
      "common.close": "Close",
      "common.delete": "Delete",
      "common.disabled": "disabled",
      "common.failed": "Failed: {e}",
      "common.saving": "Saving…",
      "common.saved": "Saved.",
      "common.failedShort": "failed",
      "cal.title": "Config —",
      "cal.canvas.alt": "stream snapshot",
      "cal.hint": "Click 2 points for the <em>tripwire</em> (yellow <strong>P1</strong> then blue <strong>P2</strong>). Click again to restart.",
      "cal.hint2": "The yellow half-plane = side A, the blue = side B. In “Inside side” pick which of the two is inside (★).",
      "cal.name": "Entrance name",
      "cal.name.ph": "e.g. North Gate (empty = entrance1)",
      "cal.name.hint1": "Name shown in the dashboard. The technical identifier",
      "cal.name.hint2": "does not change.",
      "cal.labelA": "Label A · side ?",
      "cal.labelB": "Label B · side ?",
      "cal.margin": "Margin (px)",
      "cal.method": "Method",
      "cal.method.motion": "motion (fast, static background)",
      "cal.method.hybrid": "hybrid (motion + YOLO on groups)",
      "cal.method.yolo": "yolo (full-frame, costlier)",
      "cal.inside": "“Inside the site” side",
      "cal.inside.none": "— none (outside site) —",
      "cal.mac": "Source MAC (ESP32-CAM)",
      "cal.mac.none": "— none (phone stream) —",
      "cal.mac.manual": "enter manually…",
      "cal.mac.hint": "Pick a registered ESP (it registers itself as soon as it connects) or type a MAC by hand. Empty = phone stream.",
      "cal.height": "Camera height",
      "cal.height.disable": "disable",
      "cal.height.disable.title": "Disable autotune and revert to YAML values",
      "cal.height.hint": "A single slider tunes min/max area, morphology, scale and hybrid thresholds for this camera. Dragging updates the live preview; saving applies to the worker.",
      "cal.height.preview": "Autotune preview appears here",
      "cal.status.loadErr": "Config load error: {e}",
      "cal.status.placePoints": "Place both points before saving.",
      "cal.status.noConfig": "Current config not found.",
      "cal.status.badMac": "Invalid MAC: 12 hex characters required (or leave empty).",
      "cal.status.saving": "Saving…",
      "cal.status.saved": "Saved. Worker reconfiguring (~2-3 s)…",
      "cal.advanced": "Advanced settings (tuning)",
      "tune.autotuneNote": "Motion/hybrid settings ignored: height autotune is active.",
      "tune.group.camera": "ESP32 camera (applied on boot/reconnect)",
      "tune.camera.framesize": "Resolution",
      "tune.camera.target_fps": "Target FPS",
      "tune.camera.jpeg_quality": "JPEG quality (10=best … 63=worst)",
      "tune.group.yolo": "YOLO detection",
      "tune.group.motion": "Motion (background subtraction)",
      "tune.group.hybrid": "Hybrid (motion → YOLO)",
      "tune.group.count": "Counting",
      "tune.group.adv": "Advanced",
      "tune.opt.centroid": "centroid",
      "tune.opt.bottom": "ground point (feet)",
      "tune.opt.QVGA": "QVGA (320×240)",
      "tune.opt.VGA": "VGA (640×480)",
      "tune.opt.SVGA": "SVGA (800×600)",
      "tune.opt.XGA": "XGA (1024×768)",
      "tune.opt.HD": "HD (1280×720)",
      "tune.opt.UXGA": "UXGA (1600×1200)",
      "tune.yolo.model": "Model",
      "tune.yolo.conf": "Min confidence",
      "tune.yolo.iou": "IoU (NMS)",
      "tune.yolo.imgsz": "Inference size (imgsz)",
      "tune.yolo.half": "Half precision (FP16)",
      "tune.yolo.device": "Device (0 / cpu)",
      "tune.motion.min_area": "Min area (px²)",
      "tune.motion.max_area": "Max area (px²)",
      "tune.motion.history": "BGS history (frames)",
      "tune.motion.var_threshold": "Variance threshold",
      "tune.motion.match_dist": "Match distance (px)",
      "tune.motion.min_hits": "Min hits (confirm)",
      "tune.motion.min_iou": "Min IoU (match)",
      "tune.motion.morph_open_px": "Morph. open (px)",
      "tune.motion.morph_close_px": "Morph. close (px)",
      "tune.motion.morph_close_iter": "Morph. close (iter)",
      "tune.motion.process_scale": "Process scale",
      "tune.motion.low_light_mode": "Low-light mode",
      "tune.motion.low_light_threshold": "Low-light threshold",
      "tune.motion.low_light_target": "Target luminance",
      "tune.motion.low_light_max_gamma": "Maximum gamma",
      "tune.motion.illumination_guard": "Lighting-change guard",
      "tune.motion.illumination_change_threshold": "Lighting-change threshold",
      "tune.motion.max_foreground_ratio": "Global rejection ratio",
      "tune.motion.split_oversized": "Split merged groups (experimental)",
      "tune.hybrid.ambiguous_area_px": "Ambiguous area (px²)",
      "tune.hybrid.ambiguous_aspect": "Ambiguous aspect (w/h)",
      "tune.hybrid.crop_padding_px": "Crop padding (px)",
      "tune.hybrid.yolo_conf": "YOLO confidence (crop)",
      "tune.hybrid.yolo_imgsz": "YOLO imgsz (crop)",
      "tune.hybrid.fallback_to_motion": "Fallback to motion",
      "tune.point_strategy": "Tracked point",
      "tune.every_n": "Process 1 frame in N",
      "tune.rtsp_url": "RTSP URL (override)",
      "site.title": "Site —",
      "site.modal.new": "new",
      "site.key": "Key (identifier, lowercase / digits / “_-”)",
      "site.key.ph": "e.g. main-stage",
      "site.label": "Label (display)",
      "site.label.ph": "e.g. Main Stage",
      "site.capacity": "Max capacity (0 = no cap)",
      "site.streams.legend": "Entrances included in this site",
      "site.streams.hint": "Tick the entrances that contribute to occupancy. Only entrances whose “inside” side is set (via <em>Config</em>) are eligible.",
      "site.streams.empty": "No entrance configured.",
      "site.reset": "Reset to 0",
      "site.calibrateInside": "set inside_label",
      "site.status.catalogErr": "Catalog load error: {e}",
      "site.status.loadErr": "Load error: {e}",
      "site.status.badKey": "Invalid key: lowercase / digits / “_-” only.",
      "site.status.deleted": "Deleted.",
      "site.status.resetting": "Reset…",
      "site.status.deleting": "Deleting…",
      "site.status.resetDone": "Counter reset to 0 (open_at_unix={ts}).",
      "site.confirm.delete": "Delete site “{key}”? The event history is kept.",
      "site.confirm.reset": "Reset the occupancy of “{key}” to 0? The event history is kept.",
      "esp.title": "ESP32-CAM management",
      "esp.intro": "Plug an ESP32-CAM over USB, set the network parameters below, then use the two buttons at the bottom to flash and provision it. The cam's MAC is its identifier — assign it to an entrance in <em>Config → MAC field</em>.<br /><span class=\"muted small\">Requires Chrome or Edge (Web Serial / Web USB). On Linux: add your user to the <code>dialout</code> group for serial-port access.</span>",
      "esp.net.legend": "Network settings (pushed to all new ESPs)",
      "esp.ssid": "Wi-Fi SSID",
      "esp.pass": "Wi-Fi password",
      "esp.pass.ph": "(leave empty to keep)",
      "esp.pass.ph.set": "(set — leave empty to keep)",
      "esp.pass.ph.unset": "(not set)",
      "esp.host": "Ingest server DNS / IP",
      "esp.host.ph": "peuplc.local or 192.168.1.10",
      "esp.port": "Ingest port",
      "esp.token": "Ingest token",
      "esp.token.rotate": "Regenerate",
      "esp.token.rotate.title": "Regenerate the token (ESPs will need to be re-provisioned)",
      "esp.token.hint": "Managed automatically: the dashboard generates a random token on first boot and persists it in <code>config/ingest_token</code>. <code>cam-ingest</code> reads it from that file. To use your own token, set <code>PEUPLC_INGEST_TOKEN</code> in <code>.env</code>.",
      "esp.token.configured": "configured",
      "esp.token.absent": "absent",
      "esp.flash.legend": "Flashing and provisioning (Web Serial)",
      "esp.flash.btn": "Flash the firmware",
      "esp.flash.notReady": "Firmware not built yet. Run firmware/esp32-cam/build.sh then reopen.",
      "esp.host.ph.auto": "auto: {host}",
      "esp.step1": "Plug the ESP32-CAM over USB (CP2102 or CH340).",
      "esp.step2": "On AI-Thinker: hold <strong>IO0</strong> to <strong>GND</strong> and press <strong>RST</strong> to enter flash mode. Release after clicking “Flash”.",
      "esp.step3": "Click <strong>Flash</strong>, select the serial port, wait for “All done”.",
      "esp.step4": "Click <strong>Provision</strong>, re-select the port. The reset to normal mode is automatic (no need to touch RST).",
      "esp.step5": "The ESP registers itself as soon as it connects — assign its MAC to an entrance via <em>Config → Source MAC</em>.",
      "esp.provision": "Provision Wi-Fi + server",
      "esp.log": "log",
      "esp.log.clear": "Clear",
      "esp.reg.legend": "Registered ESPs (auto)",
      "esp.reg.hint": "Every ESP that connects to <code>cam-ingest</code> registers here automatically (even unassigned). Assign it to an entrance via <em>Config → Source MAC</em>, or remove it from the list.",
      "esp.reg.empty": "No ESP has connected yet. Flash and provision a cam: it will show up here on its first connection.",
      "esp.reg.unassigned": "unassigned",
      "esp.assigned.legend": "Assigned cameras",
      "esp.assigned.hint": "Entrances with a configured <code>source_mac</code> (edited via each entrance's <em>Config</em>).",
      "esp.assigned.empty": "No camera linked yet.",
      "esp.status.saving": "Saving…",
      "esp.status.saved": "Saved.",
      "esp.status.rotating": "Regenerating token…",
      "esp.status.rotated": "Token regenerated. To re-provision: {affected}.",
      "esp.status.rotateFail": "Rotation failed: {e}",
      "esp.log.rotated": "Token regenerated. Affected streams: {affected}",
      "esp.log.rotateHint": "→ docker compose restart cam-ingest",
      "esp.log.deleteFail": "Delete failed {mac}: {e}",
      "esp.log.espFail": "/api/esp failed: {e}",
      "esp.log.flashDone": "Flash complete. Click “Provision” (reset is automatic).",
      "esp.log.flashFail": "Flash failed: {m}",
      "esp.log.flashErrUnknown": "unknown error",
      "esp.log.webtoolsFail": "Could not load esp-web-tools: {m}",
      "esp.log.configIncompleteMissing": "incomplete config: missing {missing}",
      "esp.log.configIncomplete": "incomplete config: check parameters",
      "esp.log.scriptFail": "Could not fetch the script: {e}",
      "esp.log.noPort": "No port selected.",
      "esp.log.requestPortFail": "requestPort failed: {e}",
      "esp.log.portOpen": "Serial port open (115200 8N1).",
      "esp.log.resetRun": "Reset to run mode (IO0 high, EN pulsed).",
      "esp.log.provSent": "Provisioning sent. The cam should reboot and connect.",
      "esp.log.provFail": "Provisioning failed: {e}",
      "esp.log.serialUnavailable": "navigator.serial unavailable. Use Chrome or Edge (Web Serial).",
      "esp.log.setSignalsUnsupported": "setSignals not supported ({e}); press RST manually if provisioning fails.",
      "esp.confirm.rotate": "Regenerating the token will invalidate already-flashed ESPs and requires a cam-ingest restart. Continue?",
      "esp.affected.none": "none",
      "diag.title": "Diagnostics —",
      "diag.help": "Red = motion mask. Green = normal blob, yellow = ambiguous blob (triggers YOLO in hybrid), cyan = YOLO sub-detection. Then tune <em>min_area / max_area / ambiguous_area</em> in <code>streams.yaml</code>.",
      "diag.method": "Method",
      "diag.fps": "FPS",
      "diag.res": "Resolution",
      "diag.blobs": "Blobs",
      "diag.ambig": "Ambiguous",
      "diag.yolo": "YOLO calls / yields",
      "diag.thresholds": "Current thresholds",
      "diag.bloblist": "Detailed blobs",
      "diag.area": "Area",
      "diag.waiting": "waiting for worker…",
      "diag.connecting": "connecting…",
      "diag.live": "live (updated {time})",
      "diag.waitingReason": "waiting: {reason}",
      "diag.pollErr": "poll error: {e}",
      "dir.right": "right",
      "dir.left": "left",
      "dir.down": "down",
      "dir.up": "up",
    },
  };

  let LANG = "fr";
  try {
    const stored = localStorage.getItem("peuplc_lang");
    if (stored === "fr" || stored === "en") LANG = stored;
  } catch { /* localStorage unavailable */ }

  function t(key, params) {
    const dict = I18N[LANG] || I18N.fr;
    let s = dict[key];
    if (s == null) s = I18N.fr[key];
    if (s == null) return key;
    if (params) {
      s = s.replace(/\{(\w+)\}/g, (m, k) =>
        params[k] != null ? String(params[k]) : m,
      );
    }
    return s;
  }

  function applyI18n(root) {
    root = root || document;
    root.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
    root.querySelectorAll("[data-i18n-html]").forEach((el) => {
      el.innerHTML = t(el.dataset.i18nHtml);
    });
    root.querySelectorAll("[data-i18n-ph]").forEach((el) => {
      el.placeholder = t(el.dataset.i18nPh);
    });
    root.querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });
    root.querySelectorAll("[data-i18n-aria]").forEach((el) => {
      el.setAttribute("aria-label", t(el.dataset.i18nAria));
    });
    root.querySelectorAll("[data-i18n-alt]").forEach((el) => {
      el.setAttribute("alt", t(el.dataset.i18nAlt));
    });
  }

  // Last snapshots so a language switch can instantly re-render dynamic UI.
  let lastStreams = null;
  let lastSites = null;

  function setLang(lang) {
    LANG = lang === "en" ? "en" : "fr";
    try { localStorage.setItem("peuplc_lang", LANG); } catch { /* ignore */ }
    document.documentElement.lang = LANG;
    applyI18n(document);
    const sel = document.getElementById("langSelect");
    if (sel) sel.value = LANG;
    // Re-render dynamic content that bypasses data-i18n.
    catalogCache = null;
    try { refreshCatalog(); } catch { /* not ready */ }
    if (lastStreams) applySnapshot(lastStreams);
    if (lastSites) applySites(lastSites);
    const espModalEl = document.getElementById("espModal");
    if (espModalEl && espModalEl.open && typeof window.__refreshEsp === "function") {
      window.__refreshEsp();
    }
  }

  {
    const sel = document.getElementById("langSelect");
    if (sel) {
      sel.value = LANG;
      sel.addEventListener("change", () => setLang(sel.value));
    }
    document.documentElement.lang = LANG;
    applyI18n(document);
  }

  const grid = document.getElementById("grid");
  const connEl = document.getElementById("connState");
  const netTotalEl = document.getElementById("netTotal");
  const tpl = document.getElementById("cardTpl");
  const sitesPanel = document.getElementById("sitesPanel");
  const sitesGrid = document.getElementById("sitesGrid");
  const siteTpl = document.getElementById("siteCardTpl");

  /** Cards indexed by stream name. Built lazily on first snapshot. */
  const cards = new Map();
  /** Site cards indexed by site name. */
  const siteCards = new Map();

  // ---- Drag & drop reordering -------------------------------------------
  // Generic, per-browser-persisted grid reordering. The stored order array
  // is the source of truth for layout; apply() reflows the DOM to match it
  // (skipped mid-drag so live updates don't fight the drag). Used for both
  // the entrance grid (keyed by data-stream) and the site grid (data-site).
  function makeReorder(gridEl, dataKey, storageKey) {
    let order = [];
    try {
      const rawOrder = localStorage.getItem(storageKey);
      if (rawOrder) order = JSON.parse(rawOrder) || [];
    } catch { /* ignore */ }
    const state = { dragged: null, dragging: false };
    const idOf = (el) => el.dataset[dataKey];

    function persist() {
      order = [...gridEl.children].map(idOf);
      try { localStorage.setItem(storageKey, JSON.stringify(order)); } catch { /* ignore */ }
    }
    function apply() {
      if (state.dragging) return;
      const idx = new Map(order.map((n, i) => [n, i]));
      const sorted = [...gridEl.children].sort((a, b) => {
        const ia = idx.has(idOf(a)) ? idx.get(idOf(a)) : Infinity;
        const ib = idx.has(idOf(b)) ? idx.get(idOf(b)) : Infinity;
        if (ia !== ib) return ia - ib;
        return idOf(a).localeCompare(idOf(b), undefined, { numeric: true });
      });
      for (const el of sorted) gridEl.appendChild(el);
    }
    function wire(node) {
      node.draggable = true;
      node.addEventListener("dragstart", (e) => {
        // Don't start a drag from an interactive control (keeps clicks working).
        if (e.target.closest("button, input, select, a")) {
          e.preventDefault();
          return;
        }
        state.dragged = node;
        state.dragging = true;
        node.classList.add("dragging");
        e.dataTransfer.effectAllowed = "move";
        try { e.dataTransfer.setData("text/plain", idOf(node)); } catch { /* ignore */ }
      });
      node.addEventListener("dragend", () => {
        node.classList.remove("dragging");
        state.dragging = false;
        state.dragged = null;
        persist();
      });
      node.addEventListener("dragover", (e) => {
        if (!state.dragged || state.dragged === node) return;
        e.preventDefault();
        const box = node.getBoundingClientRect();
        const before = e.clientX - box.left < box.width / 2;
        gridEl.insertBefore(state.dragged, before ? node : node.nextSibling);
      });
    }
    return {
      wire,
      apply,
      track: (id) => { if (!order.includes(id)) order.push(id); },
      forget: (id) => { order = order.filter((n) => n !== id); },
    };
  }

  const cardReorder = makeReorder(grid, "stream", "peuplc_card_order");
  const siteReorder = makeReorder(sitesGrid, "site", "peuplc_site_order");

  function setConnState(label, klass) {
    connEl.textContent = label;
    connEl.className = "pill " + klass;
  }

  function setCardEnabled(card, enabled) {
    card.classList.toggle("off", !enabled);
    const btn = card.querySelector(".toggleBtn");
    if (!btn || btn.disabled) return;
    btn.classList.toggle("on", enabled);
    btn.classList.toggle("off", !enabled);
    btn.textContent = enabled ? "ON" : "OFF";
    btn.setAttribute("aria-pressed", enabled ? "true" : "false");
    card.dataset.enabled = enabled ? "1" : "0";
  }

  function ensureCard(stream) {
    if (cards.has(stream)) return cards.get(stream);
    const node = tpl.content.firstElementChild.cloneNode(true);
    node.dataset.stream = stream;
    node.querySelector(".streamName").textContent = stream;
    applyI18n(node);
    node.querySelector(".calibrateBtn").addEventListener("click", () => openCalibration(stream));
    const diagBtn = node.querySelector(".diagBtn");
    if (diagBtn) diagBtn.addEventListener("click", () => openDiag(stream));

    const toggle = node.querySelector(".toggleBtn");
    if (toggle) {
      toggle.addEventListener("click", () => {
        const next = node.dataset.enabled !== "1";
        toggleStream(stream, next, toggle);
      });
    }

    cardReorder.wire(node);
    grid.appendChild(node);
    cards.set(stream, node);
    cardReorder.track(stream);
    return node;
  }

  function updateCard(s) {
    const card = ensureCard(s.stream);
    // Display name: cosmetic label when set, else the stable stream key.
    card.querySelector(".streamName").textContent = s.label || s.stream;
    // Snapshots only carry enabled streams, so a live update implies "on".
    setCardEnabled(card, true);
    const net = (s.a_to_b_total || 0) - (s.b_to_a_total || 0);
    const netEl = card.querySelector(".netVal");
    netEl.textContent = (net >= 0 ? "+" : "") + net;
    netEl.classList.toggle("pos", net > 0);
    netEl.classList.toggle("neg", net < 0);

    const fps = (s.fps_recent ?? 0).toFixed(1);
    card.querySelector(".fps").textContent = `${fps} fps`;

    const dot = card.querySelector(".stateDot");
    const errBox = card.querySelector(".error");
    // An enabled entrance with no publisher yet (cam not provisioned / phone
    // not live) surfaces as state="error" + "Could not open RTSP stream".
    // That's a normal "waiting for config" state, not a failure — render it
    // calmly (grey dot + muted hint) instead of a misplaced red error.
    const awaitingFeed =
      s.state === "error" && /could not open rtsp/i.test(s.error_msg || "");
    if (awaitingFeed) {
      dot.className = "stateDot waiting";
      errBox.hidden = false;
      errBox.className = "error waiting";
      errBox.textContent = t("card.waiting");
    } else {
      dot.className = "stateDot " + (s.state || "unknown");
      errBox.className = "error";
      if (s.state === "error" && s.error_msg) {
        errBox.hidden = false;
        errBox.textContent = s.error_msg;
      } else {
        errBox.hidden = true;
        errBox.textContent = "";
      }
    }

    const last = card.querySelector(".lastFrame");
    if (s.last_frame_at) {
      const age = Math.max(0, Date.now() / 1000 - s.last_frame_at);
      last.textContent = relTime(age);
    } else {
      last.textContent = "—";
    }
  }

  function recomputeNetTotal() {
    let total = 0;
    for (const card of cards.values()) {
      const n = parseInt(card.querySelector(".netVal").textContent, 10);
      if (!Number.isNaN(n)) total += n;
    }
    netTotalEl.textContent = (total >= 0 ? "+" : "") + total;
  }

  function applySnapshot(streams) {
    lastStreams = streams;
    // Live stats for enabled streams. Card existence + on/off state is owned
    // by the catalog poll (refreshCatalog), which prunes; here we only update
    // content so disabled cards keep their last value (greyed) instead of
    // vanishing — that's what makes the per-card ON/OFF toggle usable.
    for (const s of streams) updateCard(s);
    cardReorder.apply();
    recomputeNetTotal();
  }

  // ---- Entrance card catalog --------------------------------------------
  // The grid is driven by the streams catalog: one card per declared
  // entrance (enabled OR disabled). We poll every few seconds so a YAML
  // edit elsewhere is reflected without a reload. Live counts/state for
  // enabled streams arrive separately via the SSE snapshot (applySnapshot).
  // The per-card ON/OFF button rewrites streams.yaml's `enabled` flag; the
  // worker + cam-ingest both reload on the fly.

  let catalogCache = null;

  async function refreshCatalog() {
    let data;
    try {
      const r = await fetch("/api/config/streams");
      if (!r.ok) return;
      data = await r.json();
    } catch {
      return;
    }
    const streamsObj = data.streams || {};
    syncActiveCountField(streamsObj);
    const sig = JSON.stringify(
      Object.entries(streamsObj).map(([n, m]) => [n, m.enabled, m.label || n]),
    );
    if (sig === catalogCache) return;
    catalogCache = sig;

    const wanted = new Set(Object.keys(streamsObj));
    for (const [name, meta] of Object.entries(streamsObj)) {
      const card = ensureCard(name);
      card.querySelector(".streamName").textContent = meta.label || name;
      setCardEnabled(card, !!meta.enabled);
    }
    // Prune cards for entrances that no longer exist in the catalog.
    for (const [name, node] of cards) {
      if (!wanted.has(name)) {
        node.remove();
        cards.delete(name);
        cardReorder.forget(name);
      }
    }
    cardReorder.apply();
    recomputeNetTotal();
  }

  async function toggleStream(name, enabled, btn) {
    if (btn) btn.disabled = true;
    try {
      const r = await fetch(`/api/streams/${encodeURIComponent(name)}/enabled`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      // Optimistic: reflect immediately, then reconcile on next catalog tick.
      const card = cards.get(name);
      if (btn) btn.disabled = false;
      if (card) setCardEnabled(card, enabled);
      catalogCache = null;
      refreshCatalog();
    } catch (e) {
      if (btn) btn.disabled = false;
      console.warn("toggleStream failed", e);
    }
  }

  refreshCatalog();
  setInterval(refreshCatalog, 5000);

  // ---- Active entrances count -------------------------------------------
  // A single numeric field that sets how many entranceN streams are active.
  // Applying enables entrance1..N (creating missing ones) and disables the
  // rest, via POST /api/streams/active-count.

  const activeCountInput = document.getElementById("activeCountInput");
  const activeCountApply = document.getElementById("activeCountApply");
  const activeCountStatus = document.getElementById("activeCountStatus");
  let activeCountEditing = false;

  function currentActiveCount(streamsObj) {
    // Highest N among existing entranceN keys. The count controls how many
    // entrances *exist* (Apply creates 1..N and deletes the rest); per-card
    // ON/OFF is a separate "pause" that doesn't change the count.
    let max = 0;
    for (const name of Object.keys(streamsObj || {})) {
      const m = /^entrance(\d+)$/.exec(name);
      if (m) max = Math.max(max, parseInt(m[1], 10));
    }
    return max;
  }

  function syncActiveCountField(streamsObj) {
    if (!activeCountInput || activeCountEditing) return;
    activeCountInput.value = String(currentActiveCount(streamsObj));
  }

  if (activeCountInput) {
    activeCountInput.addEventListener("focus", () => { activeCountEditing = true; });
    activeCountInput.addEventListener("blur", () => { activeCountEditing = false; });
  }
  if (activeCountApply) {
    activeCountApply.addEventListener("click", async () => {
      const count = parseInt(activeCountInput.value, 10);
      if (Number.isNaN(count) || count < 0 || count > 100) {
        activeCountStatus.textContent = "0–100";
        return;
      }
      activeCountApply.disabled = true;
      activeCountStatus.textContent = "…";
      try {
        const r = await fetch("/api/streams/active-count", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ count }),
        });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        activeCountStatus.textContent = "✓";
        activeCountEditing = false;
        catalogCache = null;
        refreshCatalog();
        setTimeout(() => { activeCountStatus.textContent = ""; }, 1500);
      } catch (e) {
        activeCountStatus.textContent = t("common.failedShort");
        console.warn("active-count failed", e);
      } finally {
        activeCountApply.disabled = false;
      }
    });
  }

  // ---- Site cards --------------------------------------------------------

  function ensureSiteCard(name) {
    if (siteCards.has(name)) return siteCards.get(name);
    const node = siteTpl.content.firstElementChild.cloneNode(true);
    node.dataset.site = name;
    applyI18n(node);
    siteReorder.wire(node);
    sitesGrid.appendChild(node);
    siteCards.set(name, node);
    siteReorder.track(name);
    return node;
  }

  function classifyRate(rate) {
    if (rate == null) return "";
    if (rate >= 1.0) return "over";
    if (rate >= 0.85) return "warn";
    return "";
  }

  function updateSiteCard(site) {
    const card = ensureSiteCard(site.name);
    card.querySelector(".siteName").textContent = site.label || site.name;
    const occEl = card.querySelector(".siteOccupancy");
    occEl.textContent = site.occupancy;
    const klass = classifyRate(site.rate);
    occEl.classList.toggle("warn", klass === "warn");
    occEl.classList.toggle("over", klass === "over");

    const capEl = card.querySelector(".siteCap");
    const sepEl = card.querySelector(".siteSeparator");
    const pctEl = card.querySelector(".sitePct");
    if (site.capacity > 0) {
      capEl.textContent = site.capacity;
      capEl.hidden = false;
      sepEl.hidden = false;
      pctEl.textContent = `${Math.round((site.rate || 0) * 100)} %`;
    } else {
      capEl.hidden = true;
      sepEl.hidden = true;
      pctEl.textContent = t("sites.uncapped");
    }

    const fill = card.querySelector(".siteBarFill");
    if (site.capacity > 0) {
      const widthPct = Math.min(100, Math.max(0, (site.rate || 0) * 100));
      fill.style.width = `${widthPct}%`;
      fill.classList.toggle("warn", klass === "warn");
      fill.classList.toggle("over", klass === "over");
      fill.classList.remove("uncapped");
    } else {
      fill.style.width = "100%";
      fill.classList.add("uncapped");
      fill.classList.remove("warn", "over");
    }

    const streamNames = (site.streams || []).map((s) => s.stream).join(" · ");
    card.querySelector(".siteStreams").textContent = streamNames || "—";

    // Remember the site name set so we can prune removed sites.
    card.dataset.site = site.name;
  }

  function applySites(sites) {
    if (!sites) sites = [];
    lastSites = sites;
    const emptyHint = document.getElementById("sitesEmpty");
    if (sites.length === 0) {
      // Keep the panel visible (it has the "+ Site" CTA) but blank the
      // grid and show the friendly empty state.
      for (const [name, node] of siteCards) {
        node.remove();
        siteCards.delete(name);
        siteReorder.forget(name);
      }
      if (emptyHint) emptyHint.hidden = false;
      return;
    }
    if (emptyHint) emptyHint.hidden = true;
    const wanted = new Set(sites.map((s) => s.name));
    for (const s of sites) updateSiteCard(s);
    // Prune cards for sites that disappeared from the config.
    for (const [name, node] of siteCards) {
      if (!wanted.has(name)) {
        node.remove();
        siteCards.delete(name);
        siteReorder.forget(name);
      }
    }
    siteReorder.apply();
  }

  function formatAge(secs) {
    if (secs < 60) return `${Math.round(secs)}s`;
    if (secs < 3600) return `${Math.round(secs / 60)}m`;
    return `${Math.round(secs / 3600)}h`;
  }

  // Human "time since" string. Sub-second collapses to a standalone
  // "just now" (no "… ago" wrapper, which would read "just now ago").
  function relTime(secs) {
    if (secs < 1) return t("time.now");
    return t("time.ago", { age: formatAge(secs) });
  }

  // ---- SSE wiring ---------------------------------------------------------

  let evtSource = null;
  let retryDelay = 1000;

  function connect() {
    setConnState(t("conn.connecting"), "pill-yellow");
    evtSource = new EventSource("/sse/feed");

    evtSource.onopen = () => {
      setConnState(t("conn.connected"), "pill-green");
      retryDelay = 1000;
    };

    evtSource.onmessage = (msg) => {
      let data;
      try { data = JSON.parse(msg.data); } catch { return; }
      if (data.type === "snapshot") {
        applySnapshot(data.streams);
        applySites(data.sites);
      }
    };

    evtSource.onerror = () => {
      setConnState(t("conn.disconnected"), "pill-red");
      evtSource.close();
      evtSource = null;
      setTimeout(connect, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 15000);
    };
  }

  async function bootstrap() {
    try {
      const r = await fetch("/api/streams");
      const data = await r.json();
      applySnapshot(data.streams);
    } catch (e) {
      // SSE will refresh as soon as it connects.
    }
    try {
      const r = await fetch("/api/sites");
      const data = await r.json();
      applySites(data.sites);
    } catch (e) { /* ignore — SSE will refresh */ }
  }

  // ---- Calibration modal --------------------------------------------------

  const calModal = document.getElementById("calModal");
  const calImg = document.getElementById("calImg");
  const calCanvas = document.getElementById("calCanvas");
  const calStream = document.getElementById("calStream");
  const calName = document.getElementById("calName");
  const calNameKey = document.getElementById("calNameKey");
  const calLabelA = document.getElementById("calLabelA");
  const calLabelB = document.getElementById("calLabelB");
  const calMargin = document.getElementById("calMargin");
  const calMethod = document.getElementById("calMethod");
  const calInside = document.getElementById("calInside");
  const calMacSelect = document.getElementById("calMacSelect");
  const calStatus = calModal.querySelector(".cal-status");
  const calSaveBtn = calModal.querySelector(".cal-save");
  const calClicksEl = document.getElementById("calClicks");

  /**
   * Cardinal label for a half-plane, derived from a unit perpendicular
   * (ux, uy) pointing into that side. Image / CSS canvas coords share the
   * convention: +y points DOWN, so a perpendicular with uy>0 points to
   * "bas" (bottom of the image), uy<0 to "haut", ux>0 to "droite", ux<0
   * to "gauche". When the perpendicular is diagonal we combine the two.
   */
  function positionLabel(ux, uy) {
    const ax = Math.abs(ux), ay = Math.abs(uy);
    if (ax > ay * 1.7) return t(ux > 0 ? "dir.right" : "dir.left");
    if (ay > ax * 1.7) return t(uy > 0 ? "dir.down" : "dir.up");
    const v = t(uy > 0 ? "dir.down" : "dir.up");
    const h = t(ux > 0 ? "dir.right" : "dir.left");
    return `${v}-${h}`;
  }

  /**
   * Cached descriptors {a: 'bas', b: 'haut'} for the currently drawn line.
   * Recomputed on every canvas redraw and read by refreshInsideLabels().
   */
  let lastSidePositions = { a: "?", b: "?" };

  function refreshInsideLabels() {
    const a = (calLabelA.value || "a").trim() || "a";
    const b = (calLabelB.value || "b").trim() || "b";
    // Rebuild option text + form labels so the operator can match the
    // colour-tinted halves on the snapshot with the form fields.
    const opts = calInside.querySelectorAll("option");
    if (opts[1]) opts[1].textContent = `A · côté ${lastSidePositions.a} · ${a}`;
    if (opts[2]) opts[2].textContent = `B · côté ${lastSidePositions.b} · ${b}`;
    const labA = document.querySelector('label[for="calLabelA"], label:has(#calLabelA)');
    const labB = document.querySelector('label[for="calLabelB"], label:has(#calLabelB)');
    if (labA) {
      const txt = labA.firstChild;
      if (txt && txt.nodeType === Node.TEXT_NODE) {
        txt.nodeValue = `Label A · côté ${lastSidePositions.a} `;
      }
    }
    if (labB) {
      const txt = labB.firstChild;
      if (txt && txt.nodeType === Node.TEXT_NODE) {
        txt.nodeValue = `Label B · côté ${lastSidePositions.b} `;
      }
    }
  }
  calLabelA.addEventListener("input", refreshInsideLabels);
  calLabelB.addEventListener("input", refreshInsideLabels);
  calInside.addEventListener("change", () => renderCalCanvas());

  /** Calibration state. Coords are in source-image space (not canvas/CSS px). */
  let cal = {
    stream: null,
    config: null,
    naturalW: 0,
    naturalH: 0,
    points: [], // [{x,y}, {x,y}] in source-image pixel space
  };

  // ---- Advanced per-stream tuning (schema-driven) -----------------------
  // Every tunable knob of StreamConfig / YoloParams / MotionParams /
  // HybridParams is described once here; the form is generated from it. To
  // expose a new pydantic field later, add ONE line (no other code change).
  // ``path`` is the dotted location inside the stream config; bounds mirror
  // the pydantic constraints so the worker never 422s on save.
  const TUNING_SCHEMA = [
    // ESP32-CAM capture settings (only for cams bound via source_mac). The
    // cam pulls these from the cam-ingest handshake reply and applies them
    // live, so no reflash is needed to retune resolution / fps / quality.
    { path: "camera.framesize", group: "camera", type: "select",
      options: ["QVGA", "VGA", "SVGA", "XGA", "HD", "UXGA"] },
    { path: "camera.target_fps", group: "camera", type: "number", min: 1, max: 30, step: 1 },
    { path: "camera.jpeg_quality", group: "camera", type: "number", min: 10, max: 63, step: 1 },
    // YOLO (method yolo + hybrid). ``model`` is an editable combobox: the
    // listed variants are suggestions but any Ultralytics weight is accepted.
    { path: "yolo.model", group: "yolo", type: "select", editable: true,
      options: ["yolo11n.pt", "yolo11s.pt", "yolo11m.pt", "yolov8n.pt",
        "yolov8s.pt", "yolov8m.pt", "yolov9t.pt", "yolov9s.pt", "yolov9m.pt"] },
    { path: "yolo.conf", group: "yolo", type: "number", min: 0, max: 1, step: 0.05 },
    { path: "yolo.iou", group: "yolo", type: "number", min: 0, max: 1, step: 0.05 },
    { path: "yolo.imgsz", group: "yolo", type: "number", min: 64, max: 4096, step: 32 },
    { path: "yolo.half", group: "yolo", type: "checkbox" },
    { path: "yolo.device", group: "yolo", type: "text", placeholder: "0 / cpu" },
    // Motion (method motion + hybrid).
    { path: "motion.min_area", group: "motion", type: "number", min: 0, step: 100 },
    { path: "motion.max_area", group: "motion", type: "number", min: 0, step: 500 },
    { path: "motion.history", group: "motion", type: "number", min: 1, step: 10 },
    { path: "motion.var_threshold", group: "motion", type: "number", min: 1, step: 1 },
    { path: "motion.match_dist", group: "motion", type: "number", min: 1, step: 5 },
    { path: "motion.min_hits", group: "motion", type: "number", min: 1, step: 1 },
    { path: "motion.min_iou", group: "motion", type: "number", min: 0, max: 1, step: 0.05 },
    { path: "motion.morph_open_px", group: "motion", type: "number", min: 0, max: 99, step: 1 },
    { path: "motion.morph_close_px", group: "motion", type: "number", min: 0, max: 99, step: 1 },
    { path: "motion.morph_close_iter", group: "motion", type: "number", min: 1, max: 5, step: 1 },
    { path: "motion.process_scale", group: "motion", type: "number", min: 0.1, max: 1, step: 0.05 },
    { path: "motion.low_light_mode", group: "motion", type: "select", options: ["off", "auto", "on"] },
    { path: "motion.low_light_threshold", group: "motion", type: "number", min: 0, max: 255, step: 1 },
    { path: "motion.low_light_target", group: "motion", type: "number", min: 1, max: 254, step: 1 },
    { path: "motion.low_light_max_gamma", group: "motion", type: "number", min: 1, max: 5, step: 0.1 },
    { path: "motion.illumination_guard", group: "motion", type: "checkbox" },
    { path: "motion.illumination_change_threshold", group: "motion", type: "number", min: 0, max: 255, step: 1 },
    { path: "motion.max_foreground_ratio", group: "motion", type: "number", min: 0.05, max: 1, step: 0.05 },
    { path: "motion.split_oversized", group: "motion", type: "checkbox" },
    // Hybrid (method hybrid only).
    { path: "hybrid.ambiguous_area_px", group: "hybrid", type: "number", min: 0, step: 500 },
    { path: "hybrid.ambiguous_aspect", group: "hybrid", type: "number", min: 0, step: 0.1 },
    { path: "hybrid.crop_padding_px", group: "hybrid", type: "number", min: 0, step: 4 },
    { path: "hybrid.yolo_conf", group: "hybrid", type: "number", min: 0, max: 1, step: 0.05 },
    { path: "hybrid.yolo_imgsz", group: "hybrid", type: "number", min: 64, max: 4096, step: 32 },
    { path: "hybrid.fallback_to_motion", group: "hybrid", type: "checkbox" },
    // Counting (all methods).
    { path: "point_strategy", group: "count", type: "select", options: ["centroid", "bottom"] },
    { path: "every_n", group: "count", type: "number", min: 1, step: 1 },
    // Advanced escape hatches.
    { path: "rtsp_url", group: "adv", type: "text", placeholder: "rtsp://…" },
  ];
  const TUNE_GROUPS = ["camera", "yolo", "motion", "hybrid", "count", "adv"];
  // Which methods each group applies to (drives show/hide). The camera group
  // is independent of the detection method (it configures the source cam),
  // so it shows for all methods.
  const GROUP_METHODS = {
    camera: ["motion", "yolo", "hybrid"],
    yolo: ["yolo", "hybrid"],
    motion: ["motion", "hybrid"],
    hybrid: ["hybrid"],
    count: ["motion", "yolo", "hybrid"],
    adv: ["motion", "yolo", "hybrid"],
  };
  // Groups whose values are overridden by the mount-height autotune.
  const AUTOTUNE_GROUPS = new Set(["motion", "hybrid"]);

  function getByPath(obj, path) {
    return path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj);
  }
  function setByPath(obj, path, value) {
    const parts = path.split(".");
    let cur = obj;
    for (let i = 0; i < parts.length - 1; i++) {
      const k = parts[i];
      if (cur[k] == null || typeof cur[k] !== "object") cur[k] = {};
      cur = cur[k];
    }
    cur[parts[parts.length - 1]] = value;
  }
  function tuneFieldId(path) {
    return "tune-" + path.replace(/\./g, "-");
  }

  function buildTuneField(f) {
    const id = tuneFieldId(f.path);
    const label = document.createElement("label");
    label.className = "cal-tune-field";
    if (f.type === "checkbox") label.classList.add("cal-tune-check");
    const span = document.createElement("span");
    span.dataset.i18n = "tune." + f.path;
    span.textContent = t("tune." + f.path);

    let input;
    if (f.type === "select" && f.editable) {
      input = document.createElement("input");
      input.setAttribute("list", id + "-list");
      const dl = document.createElement("datalist");
      dl.id = id + "-list";
      for (const opt of f.options) dl.appendChild(new Option(opt, opt));
      label.appendChild(dl);
    } else if (f.type === "select") {
      input = document.createElement("select");
      for (const opt of f.options) {
        const o = new Option(t("tune.opt." + opt), opt);
        o.dataset.i18n = "tune.opt." + opt;
        input.appendChild(o);
      }
    } else if (f.type === "checkbox") {
      input = document.createElement("input");
      input.type = "checkbox";
    } else {
      input = document.createElement("input");
      input.type = f.type === "text" ? "text" : "number";
      if (f.min != null) input.min = f.min;
      if (f.max != null) input.max = f.max;
      if (f.step != null) input.step = f.step;
      if (f.placeholder) input.placeholder = f.placeholder;
    }
    input.id = id;
    input.dataset.path = f.path;
    input.dataset.fieldType = f.type;

    // Editing a knob that the height-autotune controls means the operator
    // wants manual values -> turn autotune off (mirror of the slider, which
    // turns it ON when dragged).
    if (AUTOTUNE_GROUPS.has(f.group)) {
      input.addEventListener("input", () => {
        if (cal && cal.autotuneEnabled) {
          cal.autotuneEnabled = false;
          document.getElementById("calHeightPreview")?.classList.add("disabled");
          syncTuningVisibility();
        }
      });
    }

    label.appendChild(span);
    label.appendChild(input);
    return label;
  }

  function renderTuning() {
    const host = document.getElementById("calTuningGroups");
    if (!host) return;
    host.innerHTML = "";
    for (const group of TUNE_GROUPS) {
      const fields = TUNING_SCHEMA.filter((f) => f.group === group);
      if (!fields.length) continue;
      const fs = document.createElement("fieldset");
      fs.className = "cal-tune-group";
      fs.dataset.group = group;
      const lg = document.createElement("legend");
      lg.dataset.i18n = "tune.group." + group;
      lg.textContent = t("tune.group." + group);
      fs.appendChild(lg);
      const wrap = document.createElement("div");
      wrap.className = "cal-tune-fields";
      for (const f of fields) wrap.appendChild(buildTuneField(f));
      fs.appendChild(wrap);
      host.appendChild(fs);
    }
  }

  // Show only the groups relevant to the chosen method; grey out the
  // motion/hybrid groups while height-autotune owns those knobs.
  function syncTuningVisibility() {
    const host = document.getElementById("calTuningGroups");
    if (!host) return;
    const method = (calMethod && calMethod.value) || "motion";
    const autotuneOn = !!(cal && cal.autotuneEnabled);
    host.querySelectorAll("fieldset[data-group]").forEach((fs) => {
      const g = fs.dataset.group;
      fs.hidden = !((GROUP_METHODS[g] || []).includes(method));
      const overridden = AUTOTUNE_GROUPS.has(g) && autotuneOn;
      fs.classList.toggle("disabled", overridden);
      fs.querySelectorAll("input, select").forEach((el) => {
        el.disabled = overridden;
      });
    });
    const note = document.getElementById("calTuneAutotuneNote");
    if (note) {
      note.hidden = !(autotuneOn && ["motion", "hybrid"].includes(method));
    }
  }

  // Fill the generated inputs from a stream config object.
  function applyTuningFromConfig(c) {
    for (const f of TUNING_SCHEMA) {
      const el = document.getElementById(tuneFieldId(f.path));
      if (!el) continue;
      const v = getByPath(c, f.path);
      if (f.type === "checkbox") {
        el.checked = !!v;
      } else {
        el.value = v != null ? String(v) : "";
      }
    }
  }

  // Write all tuning inputs into the PUT body (mutates nested blocks).
  function applyTuningToBody(body) {
    for (const f of TUNING_SCHEMA) {
      const el = document.getElementById(tuneFieldId(f.path));
      if (!el) continue;
      if (f.type === "checkbox") {
        setByPath(body, f.path, el.checked);
      } else if (f.type === "number") {
        if (el.value === "") continue; // keep the existing/default value
        const n = Number(el.value);
        if (!Number.isNaN(n)) setByPath(body, f.path, n);
      } else {
        const s = el.value.trim();
        // Optional text fields (device, rtsp_url) map empty -> null.
        setByPath(body, f.path, s === "" ? null : s);
      }
    }
  }

  renderTuning();
  if (calMethod) calMethod.addEventListener("change", syncTuningVisibility);

  function setCalStatus(text, klass = "") {
    calStatus.textContent = text;
    calStatus.className = "cal-status " + klass;
  }

  function clientToImageCoords(evt) {
    const rect = calCanvas.getBoundingClientRect();
    const xRatio = cal.naturalW / rect.width;
    const yRatio = cal.naturalH / rect.height;
    return {
      x: Math.max(0, Math.min(cal.naturalW, Math.round((evt.clientX - rect.left) * xRatio))),
      y: Math.max(0, Math.min(cal.naturalH, Math.round((evt.clientY - rect.top) * yRatio))),
    };
  }

  function roundRectPath(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + w - r, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + r);
    ctx.lineTo(x + w, y + h - r);
    ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
    ctx.lineTo(x + r, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - r);
    ctx.lineTo(x, y + r);
    ctx.quadraticCurveTo(x, y, x + r, y);
    ctx.closePath();
  }

  function drawSideBadge(ctx, x, y, text, color, isInside) {
    ctx.font = "600 13px ui-monospace, Menlo, Consolas, monospace";
    const metrics = ctx.measureText(text);
    const padX = 8, padY = 5;
    const w = metrics.width + padX * 2;
    const h = 22;
    roundRectPath(ctx, x - w / 2, y - h / 2, w, h, 6);
    ctx.fillStyle = "rgba(0, 0, 0, 0.78)";
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = isInside ? 2.5 : 1.4;
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, x, y);
  }

  function renderCalCanvas() {
    const ctx = calCanvas.getContext("2d");
    // Match the canvas internal resolution to the displayed image size so
    // 1 canvas px = 1 CSS px (drawing is crisp).
    const rect = calCanvas.getBoundingClientRect();
    calCanvas.width = Math.round(rect.width * window.devicePixelRatio);
    calCanvas.height = Math.round(rect.height * window.devicePixelRatio);
    ctx.setTransform(window.devicePixelRatio, 0, 0, window.devicePixelRatio, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);

    if (cal.points.length === 0) {
      lastSidePositions = { a: "?", b: "?" };
      refreshInsideLabels();
      calClicksEl.textContent = ` (0/2)`;
      return;
    }

    const toCss = (p) => ({
      x: (p.x / cal.naturalW) * rect.width,
      y: (p.y / cal.naturalH) * rect.height,
    });

    // --- Half-plane shading + side badges (only when the line is complete).
    //
    // Side A is, by convention in ppl_counter.geometry, the half-plane
    // where the cross product is positive. The unit perpendicular pointing
    // into side A in image / CSS coords (y-down) is (-dy, dx) / |line|.
    if (cal.points.length === 2) {
      const a = toCss(cal.points[0]);
      const b = toCss(cal.points[1]);
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const len = Math.hypot(dx, dy);

      const sideAColor = "#f1c40f";   // yellow
      const sideBColor = "#5ca8ea";   // soft blue
      const sideAFill  = "rgba(241, 196, 15, 0.16)";
      const sideBFill  = "rgba(92, 168, 234, 0.16)";

      if (len > 1e-6) {
        const ux = -dy / len;   // perpendicular pointing into side A
        const uy = dx / len;
        const far = Math.hypot(rect.width, rect.height) * 2;

        // Side A polygon
        ctx.fillStyle = sideAFill;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.lineTo(b.x + ux * far, b.y + uy * far);
        ctx.lineTo(a.x + ux * far, a.y + uy * far);
        ctx.closePath();
        ctx.fill();

        // Side B polygon
        ctx.fillStyle = sideBFill;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.lineTo(b.x - ux * far, b.y - uy * far);
        ctx.lineTo(a.x - ux * far, a.y - uy * far);
        ctx.closePath();
        ctx.fill();

        // Cardinal descriptors for each side. Cached so the form labels
        // and the inside-label dropdown stay in sync.
        lastSidePositions = {
          a: positionLabel(ux, uy),
          b: positionLabel(-ux, -uy),
        };

        // Place each badge slightly off the line midpoint, into its side.
        const midX = (a.x + b.x) / 2;
        const midY = (a.y + b.y) / 2;
        const offset = Math.max(34, Math.min(70, len * 0.28));
        const inside = calInside.value;  // "" | "a" | "b"
        const labelAText = (inside === "a" ? "★ " : "") + `A · ${lastSidePositions.a}`;
        const labelBText = (inside === "b" ? "★ " : "") + `B · ${lastSidePositions.b}`;
        drawSideBadge(
          ctx,
          midX + ux * offset, midY + uy * offset,
          labelAText, sideAColor, inside === "a",
        );
        drawSideBadge(
          ctx,
          midX - ux * offset, midY - uy * offset,
          labelBText, sideBColor, inside === "b",
        );
      }

      // The tripwire itself, on top of the tints.
      ctx.strokeStyle = "#5cd8a4";
      ctx.lineWidth = 3;
      ctx.shadowColor = "rgba(0,0,0,0.6)";
      ctx.shadowBlur = 4;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
      ctx.shadowBlur = 0;
    } else {
      lastSidePositions = { a: "?", b: "?" };
    }

    // Endpoints (P1 = yellow = side A's accent, P2 = blue = side B's accent;
    // helps the operator remember which endpoint determined the orientation).
    cal.points.forEach((p, i) => {
      const c = toCss(p);
      ctx.fillStyle = i === 0 ? "#f1c40f" : "#5ca8ea";
      ctx.strokeStyle = "#000";
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(c.x, c.y, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#fff";
      ctx.font = "bold 10px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(i === 0 ? "P1" : "P2", c.x, c.y);
    });

    refreshInsideLabels();
    calClicksEl.textContent = ` (${cal.points.length}/2)`;
  }

  /**
   * Autotune helpers — must stay numerically in sync with
   * ppl_counter.autotune.derive_params(). Duplicated client-side so
   * the slider can show a live preview without a round-trip to the
   * backend on every drag tick (and so the operator can see what
   * "current value" means before saving).
   */
  const AUTOTUNE_AREA_K = 0.16;
  function autotuneDerive(heightM, frameW, frameH) {
    const fw = frameW > 0 ? frameW : 1080;
    const fh = frameH > 0 ? frameH : 1920;
    const h = Math.max(0.5, Number(heightM) || 0.5);
    const area = Math.max(100, AUTOTUNE_AREA_K * fw * fh / (h * h));
    const diameter = Math.sqrt(area);
    let scale = 1.0;
    if (area > 200000) scale = 0.33;
    else if (area > 80000) scale = 0.5;
    let close = Math.max(7, Math.round(diameter * 0.18));
    if (close % 2 === 0) close += 1;
    return {
      area: Math.round(area),
      diameter: Math.round(diameter),
      min_area: Math.max(200, Math.round(area * 0.05)),
      max_area: Math.max(2000, Math.round(area * 4.0)),
      morph_close_px: close,
      ambiguous_area_px: Math.max(2000, Math.round(area * 1.8)),
      process_scale: scale,
    };
  }
  function renderHeightPreview() {
    const previewEl = document.getElementById("calHeightPreview");
    const valEl = document.getElementById("calHeightVal");
    if (!previewEl || !valEl) return;
    const h = Number(document.getElementById("calHeight").value);
    valEl.textContent = h.toFixed(1);
    const d = autotuneDerive(h, cal.naturalW, cal.naturalH);
    previewEl.innerHTML =
      `Silhouette typique <strong>${d.diameter}px Ø</strong> (${d.area}px²) &middot; ` +
      `min/max aire <strong>${d.min_area} / ${d.max_area}</strong> &middot; ` +
      `morph close <strong>${d.morph_close_px}px</strong> &middot; ` +
      `scale BGS <strong>×${d.process_scale}</strong> &middot; ` +
      `ambig (hybrid) <strong>${d.ambiguous_area_px}px²</strong>`;
  }

  // Populate the "MAC source" dropdown from the self-registration list so an
  // operator can pick a cam that has connected instead of typing its MAC.
  // ``currentMac`` (the stream's existing source_mac, canonical or null) is
  // always present as an option even if it hasn't re-registered recently.
  const calMacInputEl = () => document.getElementById("calSourceMac");
  async function populateMacOptions(currentMac) {
    if (!calMacSelect) return;
    let registered = [];
    try {
      const r = await fetch("/api/esp/registry");
      if (r.ok) registered = (await r.json()).registered || [];
    } catch { /* offline: dropdown just shows none/manual */ }
    const cur = (currentMac || "").replace(/[^0-9a-f]/gi, "").toLowerCase();
    const macs = new Map();
    for (const e of registered) if (e.mac) macs.set(e.mac, e);
    if (cur && !macs.has(cur)) macs.set(cur, { mac: cur });

    calMacSelect.innerHTML = "";
    const optNone = new Option(t("cal.mac.none"), "");
    calMacSelect.appendChild(optNone);
    for (const [mac, e] of macs) {
      const bits = [formatMac(mac)];
      if (e.assigned_stream) bits.push(`→ ${e.assigned_stream}`);
      else if (e.last_status && e.last_status !== "ok") bits.push(`(${e.last_status})`);
      if (e.fw) bits.push(`fw ${e.fw}`);
      calMacSelect.appendChild(new Option(bits.join("  "), mac));
    }
    calMacSelect.appendChild(new Option(t("cal.mac.manual"), "__manual__"));
    calMacSelect.value = cur || "";
    syncMacManualVisibility();
  }

  function syncMacManualVisibility() {
    const input = calMacInputEl();
    if (!calMacSelect || !input) return;
    const manual = calMacSelect.value === "__manual__";
    input.hidden = !manual;
    if (manual && !input.value) input.focus();
  }

  // Effective canonical MAC chosen in the modal ("" = none).
  function selectedMac() {
    if (!calMacSelect) {
      const input = calMacInputEl();
      return input ? input.value.replace(/[^0-9a-f]/gi, "").toLowerCase() : "";
    }
    if (calMacSelect.value === "__manual__") {
      const input = calMacInputEl();
      return input ? input.value.replace(/[^0-9a-f]/gi, "").toLowerCase() : "";
    }
    return (calMacSelect.value || "").replace(/[^0-9a-f]/gi, "").toLowerCase();
  }

  if (calMacSelect) {
    calMacSelect.addEventListener("change", syncMacManualVisibility);
  }

  async function openCalibration(stream) {
    cal = { stream, config: null, naturalW: 0, naturalH: 0, points: [] };
    calStream.textContent = stream;
    if (calNameKey) calNameKey.textContent = stream;
    setCalStatus("");
    calSaveBtn.disabled = false;

    try {
      const r = await fetch(`/api/streams/${encodeURIComponent(stream)}/config`);
      if (!r.ok) throw new Error("HTTP " + r.status);
      const c = await r.json();
      cal.config = c;
      const line = c.line || [0, 0, 0, 0];
      cal.points = [
        { x: line[0], y: line[1] },
        { x: line[2], y: line[3] },
      ];
      if (calName) calName.value = c.label || "";
      calLabelA.value = c.label_a || "a";
      calLabelB.value = c.label_b || "b";
      calMargin.value = c.margin_px ?? 20;
      calMethod.value = c.method || "motion";
      applyTuningFromConfig(c);
      calInside.value = c.inside_label || "";
      const calMac = document.getElementById("calSourceMac");
      if (calMac) calMac.value = formatMac(c.source_mac);
      await populateMacOptions(c.source_mac);
      // Initialise the height slider from the current config. ``null``
      // means "autotune disabled" — display 3.0 m as a neutral starting
      // point but track that state so save() doesn't accidentally
      // enable autotune.
      const calHeight = document.getElementById("calHeight");
      if (calHeight) {
        const h = c.mount_height_m;
        cal.autotuneEnabled = h != null;
        calHeight.value = h != null ? String(h) : "3.0";
        renderHeightPreview();
        document.getElementById("calHeightPreview")?.classList.toggle(
          "disabled", !cal.autotuneEnabled,
        );
      }
      refreshInsideLabels();
      syncTuningVisibility();
    } catch (e) {
      setCalStatus(t("cal.status.loadErr", { e: e.message }), "err");
      calSaveBtn.disabled = true;
    }

    // Force a cache-busting query so the snapshot is fresh.
    calImg.src = `/api/streams/${encodeURIComponent(stream)}/snapshot.jpg?t=${Date.now()}`;
    calModal.showModal();
  }

  // Slider interactions: any drag re-enables autotune (operator clearly
  // wants the slider behavior); the small "disable" link wipes the
  // field back to null so the worker reverts to YAML values.
  const calHeightEl = document.getElementById("calHeight");
  if (calHeightEl) {
    calHeightEl.addEventListener("input", () => {
      cal.autotuneEnabled = true;
      document.getElementById("calHeightPreview")?.classList.remove("disabled");
      renderHeightPreview();
      syncTuningVisibility();
    });
  }
  const calHeightClear = document.getElementById("calHeightClear");
  if (calHeightClear) {
    calHeightClear.addEventListener("click", () => {
      cal.autotuneEnabled = false;
      document.getElementById("calHeightPreview")?.classList.add("disabled");
      syncTuningVisibility();
    });
  }

  calImg.addEventListener("load", () => {
    cal.naturalW = calImg.naturalWidth || 1;
    cal.naturalH = calImg.naturalHeight || 1;
    renderCalCanvas();
  });
  window.addEventListener("resize", renderCalCanvas);

  calCanvas.addEventListener("click", (evt) => {
    const p = clientToImageCoords(evt);
    if (cal.points.length >= 2) cal.points = [];
    cal.points.push(p);
    renderCalCanvas();
  });

  calModal.querySelector(".cal-close").addEventListener("click", () => calModal.close());
  calModal.querySelector(".cal-cancel").addEventListener("click", () => calModal.close());

  calSaveBtn.addEventListener("click", async () => {
    if (cal.points.length !== 2) {
      setCalStatus(t("cal.status.placePoints"), "err");
      return;
    }
    if (!cal.config) {
      setCalStatus(t("cal.status.noConfig"), "err");
      return;
    }
    // Effective MAC: dropdown selection, or the manual input when chosen.
    const macCanon = selectedMac();
    if (macCanon && macCanon.length !== 12) {
      setCalStatus(t("cal.status.badMac"), "err");
      return;
    }
    const calHeightInput = document.getElementById("calHeight");
    const mountHeightM = cal.autotuneEnabled && calHeightInput
      ? Number(calHeightInput.value) || null
      : null;
    const body = Object.assign({}, cal.config, {
      line: [cal.points[0].x, cal.points[0].y, cal.points[1].x, cal.points[1].y],
      label: (calName && calName.value.trim()) || null,
      label_a: calLabelA.value.trim() || "a",
      label_b: calLabelB.value.trim() || "b",
      margin_px: Number(calMargin.value) || 20,
      method: calMethod.value,
      // Map the empty string back to null so StreamConfig accepts it
      // (Literal["a", "b"] | None — no empty string allowed).
      inside_label: calInside.value || null,
      source_mac: macCanon || null,
      mount_height_m: mountHeightM,
      // Shallow-clone the nested blocks so applyTuningToBody mutates copies,
      // not the cached cal.config objects.
      camera: Object.assign({}, cal.config.camera),
      yolo: Object.assign({}, cal.config.yolo),
      motion: Object.assign({}, cal.config.motion),
      hybrid: Object.assign({}, cal.config.hybrid),
    });
    // Overlay every advanced tuning knob (yolo/motion/hybrid/point/every_n…).
    applyTuningToBody(body);
    setCalStatus(t("cal.status.saving"));
    calSaveBtn.disabled = true;
    try {
      const r = await fetch(`/api/streams/${encodeURIComponent(cal.stream)}/config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) {
        const txt = await r.text();
        throw new Error("HTTP " + r.status + " · " + txt.slice(0, 200));
      }
      setCalStatus(t("cal.status.saved"), "ok");
      setTimeout(() => calModal.close(), 1200);
    } catch (e) {
      setCalStatus(t("common.failed", { e: e.message }), "err");
    } finally {
      calSaveBtn.disabled = false;
    }
  });

  // ---- Site management modal ---------------------------------------------

  const siteModal = document.getElementById("siteModal");
  const siteModalTitle = document.getElementById("siteModalTitle");
  const siteKey = document.getElementById("siteKey");
  const siteLabel = document.getElementById("siteLabel");
  const siteCapacity = document.getElementById("siteCapacity");
  const siteStreamList = document.getElementById("siteStreamList");
  const siteStatus = siteModal.querySelector(".cal-status");
  const siteSaveBtn = siteModal.querySelector(".site-save");
  const siteDeleteBtn = siteModal.querySelector(".site-delete");
  const siteResetBtn = siteModal.querySelector(".site-reset");
  const newSiteBtn = document.getElementById("newSiteBtn");

  /** Site editor state. */
  let siteEdit = {
    isNew: true,
    originalKey: null,        // null when creating
    streamsCatalog: {},       // { name: { enabled, label_a, label_b, inside_label } }
    initialStreams: new Set(),
    openAtUnix: 0,
  };

  function setSiteStatus(text, klass = "") {
    siteStatus.textContent = text;
    siteStatus.className = "cal-status " + klass;
  }

  function renderStreamCatalog(catalog, selected) {
    siteStreamList.innerHTML = "";
    const entries = Object.entries(catalog).sort((a, b) => a[0].localeCompare(b[0]));
    if (entries.length === 0) {
      siteStreamList.innerHTML = `<div class='muted small'>${t("site.streams.empty")}</div>`;
      return;
    }
    for (const [name, meta] of entries) {
      const eligible = !!meta.inside_label;
      const row = document.createElement("label");
      row.className = "site-stream-item" + (eligible ? "" : " disabled");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = name;
      cb.disabled = !eligible;
      cb.checked = selected.has(name) && eligible;
      const nm = document.createElement("span");
      nm.className = "name";
      const display = meta.label || name;
      nm.textContent = display;
      // Keep the stable technical key visible (muted) when a custom label
      // is in use, so the operator can still tell which entrance it maps to.
      if (display !== name) {
        const key = document.createElement("span");
        key.className = "muted small";
        key.textContent = " (" + name + ")";
        nm.appendChild(key);
      }
      row.appendChild(cb);
      row.appendChild(nm);
      if (!eligible) {
        const b = document.createElement("span");
        b.className = "badge warn";
        b.textContent = t("site.calibrateInside");
        row.appendChild(b);
      } else {
        const b = document.createElement("span");
        b.className = "badge";
        b.textContent = "in=" + meta.inside_label;
        row.appendChild(b);
      }
      if (!meta.enabled) {
        const d = document.createElement("span");
        d.className = "badge";
        d.textContent = t("common.disabled");
        row.appendChild(d);
      }
      siteStreamList.appendChild(row);
    }
  }

  async function loadStreamCatalog() {
    const r = await fetch("/api/config/streams");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const data = await r.json();
    return data.streams || {};
  }

  async function openSiteEditor(siteName /* null for new */) {
    setSiteStatus("");
    siteSaveBtn.disabled = false;
    siteEdit.isNew = !siteName;
    siteEdit.originalKey = siteName || null;
    siteModalTitle.textContent = siteName ? siteName : t("site.modal.new");
    siteDeleteBtn.hidden = siteEdit.isNew;
    siteResetBtn.hidden = siteEdit.isNew;
    siteKey.readOnly = !siteEdit.isNew;  // can't rename existing sites

    try {
      siteEdit.streamsCatalog = await loadStreamCatalog();
    } catch (e) {
      setSiteStatus(t("site.status.catalogErr", { e: e.message }), "err");
      siteSaveBtn.disabled = true;
      siteEdit.streamsCatalog = {};
    }

    if (siteEdit.isNew) {
      siteKey.value = "";
      siteLabel.value = "";
      siteCapacity.value = 0;
      siteEdit.initialStreams = new Set();
      siteEdit.openAtUnix = 0;
    } else {
      try {
        const r = await fetch(`/api/sites/${encodeURIComponent(siteName)}/config`);
        if (!r.ok) throw new Error("HTTP " + r.status);
        const cfg = await r.json();
        siteKey.value = siteName;
        siteLabel.value = cfg.label || "";
        siteCapacity.value = cfg.capacity ?? 0;
        siteEdit.initialStreams = new Set(cfg.streams || []);
        siteEdit.openAtUnix = cfg.open_at_unix || 0;
      } catch (e) {
        setSiteStatus(t("site.status.loadErr", { e: e.message }), "err");
        siteSaveBtn.disabled = true;
      }
    }
    renderStreamCatalog(siteEdit.streamsCatalog, siteEdit.initialStreams);
    siteModal.showModal();
  }

  function collectSelectedStreams() {
    return Array.from(siteStreamList.querySelectorAll("input[type=checkbox]"))
      .filter((cb) => cb.checked && !cb.disabled)
      .map((cb) => cb.value);
  }

  newSiteBtn.addEventListener("click", () => openSiteEditor(null));

  // Hook up the edit cog button on each site card (delegation since cards are
  // recreated on each snapshot).
  sitesGrid.addEventListener("click", (evt) => {
    const btn = evt.target.closest(".siteEditBtn");
    if (!btn) return;
    const card = btn.closest(".siteCard");
    if (!card) return;
    openSiteEditor(card.dataset.site);
  });

  // Generic close/cancel buttons. The original close handler only knew the
  // calibration modal — extend it to handle the site modal too.
  document.querySelectorAll(".cal-close, .cal-cancel").forEach((el) => {
    if (el.dataset.target === "siteModal") {
      el.addEventListener("click", () => siteModal.close());
    }
  });

  siteSaveBtn.addEventListener("click", async () => {
    const key = siteKey.value.trim();
    if (!/^[a-z0-9][a-z0-9_-]*$/.test(key)) {
      setSiteStatus(t("site.status.badKey"), "err");
      return;
    }
    const body = {
      capacity: Math.max(0, parseInt(siteCapacity.value, 10) || 0),
      streams: collectSelectedStreams(),
      label: siteLabel.value.trim() || null,
      open_at_unix: siteEdit.openAtUnix,
    };
    setSiteStatus(t("common.saving"));
    siteSaveBtn.disabled = true;
    try {
      const r = await fetch(`/api/sites/${encodeURIComponent(key)}/config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) {
        const txt = await r.text();
        throw new Error("HTTP " + r.status + " · " + txt.slice(0, 300));
      }
      setSiteStatus(t("common.saved"), "ok");
      setTimeout(() => siteModal.close(), 800);
    } catch (e) {
      setSiteStatus(t("common.failed", { e: e.message }), "err");
    } finally {
      siteSaveBtn.disabled = false;
    }
  });

  siteDeleteBtn.addEventListener("click", async () => {
    const key = siteEdit.originalKey;
    if (!key) return;
    if (!confirm(t("site.confirm.delete", { key }))) {
      return;
    }
    setSiteStatus(t("site.status.deleting"));
    try {
      const r = await fetch(`/api/sites/${encodeURIComponent(key)}`, { method: "DELETE" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      // Remove the card immediately for snappier UI; SSE snapshot will
      // confirm shortly.
      const card = siteCards.get(key);
      if (card) { card.remove(); siteCards.delete(key); }
      setSiteStatus(t("site.status.deleted"), "ok");
      setTimeout(() => siteModal.close(), 500);
    } catch (e) {
      setSiteStatus(t("common.failed", { e: e.message }), "err");
    }
  });

  siteResetBtn.addEventListener("click", async () => {
    const key = siteEdit.originalKey;
    if (!key) return;
    if (!confirm(t("site.confirm.reset", { key }))) {
      return;
    }
    setSiteStatus(t("site.status.resetting"));
    try {
      const r = await fetch(`/api/sites/${encodeURIComponent(key)}/reset`, { method: "POST" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const data = await r.json();
      siteEdit.openAtUnix = data.open_at_unix;
      setSiteStatus(t("site.status.resetDone", { ts: Math.round(data.open_at_unix) }), "ok");
    } catch (e) {
      setSiteStatus(t("common.failed", { e: e.message }), "err");
    }
  });

  // ---- ESP32-CAM management modal ---------------------------------------
  //
  // Two browser APIs at play here:
  //   * Web Serial — `navigator.serial.requestPort()` + .open(). Used to
  //     send our CLI commands (`set ssid X`, etc.) post-flash.
  //   * esp-web-tools — a custom element from ESPHome that owns the
  //     flashing flow (ROM bootloader handshake, erase, write, verify).
  //     Loaded lazily from /static/vendor/esp-web-tools/ because the
  //     bundle is ~500 KB and most operators never click "Flash".
  //
  // Browser support: Web Serial is Chromium-only (Chrome / Edge / Opera).
  // Firefox / Safari users see a clear error in the log instead of a
  // mysterious silent failure.

  const espModal = document.getElementById("espModal");
  const espBtn = document.getElementById("espBtn");

  function formatMac(macHex) {
    if (!macHex) return "";
    const c = macHex.replace(/[^0-9a-f]/gi, "").toLowerCase();
    if (c.length !== 12) return macHex;
    return c.match(/.{2}/g).join(":").toUpperCase();
  }

  if (espBtn && espModal) {
    const espSsid = document.getElementById("espSsid");
    const espPass = document.getElementById("espPass");
    const espHost = document.getElementById("espHost");
    const espPort = document.getElementById("espPort");
    const espTokenState = document.getElementById("espTokenState");
    const espTokenRotate = document.getElementById("espTokenRotate");
    const espSaveBtn = document.getElementById("espSaveBtn");
    const espStatus = espModal.querySelector(".esp-status");
    const espFlashSlot = document.getElementById("espFlashSlot");
    const espProvisionBtn = document.getElementById("espProvisionBtn");
    const espLog = document.getElementById("espLog");
    const espLogClear = document.getElementById("espLogClear");
    const espCamList = document.getElementById("espCamList");
    const espCamsEmpty = document.getElementById("espCamsEmpty");
    const espRegistryList = document.getElementById("espRegistryList");
    const espRegistryEmpty = document.getElementById("espRegistryEmpty");

    function logEsp(line, klass = "") {
      const span = document.createElement("span");
      if (klass) span.className = klass;
      const stamp = new Date().toTimeString().slice(0, 8);
      span.textContent = `[${stamp}] ${line}\n`;
      espLog.appendChild(span);
      espLog.scrollTop = espLog.scrollHeight;
    }
    espLogClear.addEventListener("click", () => { espLog.innerHTML = ""; });

    function setEspStatus(text, klass = "") {
      espStatus.textContent = text || "";
      espStatus.className = "esp-status muted small " + klass;
    }

    // What to pre-fill the ESP ingest-host field with when nothing has
    // been saved yet. We use the current browser hostname so deploying
    // behind any domain (people.haqc.ca, a LAN IP, a Tailscale magic
    // DNS name) auto-suggests itself. Loopback addresses are explicitly
    // skipped because ESPs are never on the same machine as the dashboard.
    function _suggestIngestHost() {
      const h = (window.location.hostname || "").trim();
      if (!h) return "";
      if (h === "localhost" || h === "127.0.0.1" || h === "::1") return "";
      return h;
    }

    function renderCamList(cams) {
      espCamList.innerHTML = "";
      if (!cams || cams.length === 0) {
        espCamsEmpty.hidden = false;
        return;
      }
      espCamsEmpty.hidden = true;
      for (const cam of cams) {
        const li = document.createElement("li");
        const stream = document.createElement("span");
        stream.className = "stream";
        stream.textContent = cam.stream;
        const mac = document.createElement("span");
        mac.className = "mac";
        mac.textContent = formatMac(cam.mac);
        li.append(stream, mac);
        if (cam.enabled === false) {
          const pill = document.createElement("span");
          pill.className = "disabled-pill";
          pill.textContent = t("common.disabled");
          li.append(pill);
        }
        espCamList.appendChild(li);
      }
    }

    function _ageStr(unix) {
      if (!unix) return "—";
      const age = Math.max(0, Date.now() / 1000 - unix);
      return relTime(age);
    }

    function renderRegistryList(items) {
      if (!espRegistryList) return;
      espRegistryList.innerHTML = "";
      if (!items || items.length === 0) {
        if (espRegistryEmpty) espRegistryEmpty.hidden = false;
        return;
      }
      if (espRegistryEmpty) espRegistryEmpty.hidden = true;
      for (const e of items) {
        const li = document.createElement("li");

        const mac = document.createElement("span");
        mac.className = "mac";
        mac.textContent = formatMac(e.mac);
        li.append(mac);

        const meta = document.createElement("span");
        meta.className = "muted small";
        const bits = [];
        if (e.assigned_stream) bits.push(`→ ${e.assigned_stream}`);
        else bits.push(t("esp.reg.unassigned"));
        if (e.fw) bits.push(`fw ${e.fw}`);
        if (e.last_status && e.last_status !== "ok") bits.push(e.last_status);
        bits.push(_ageStr(e.last_seen));
        meta.textContent = bits.join(" · ");
        li.append(meta);

        const del = document.createElement("button");
        del.type = "button";
        del.className = "ghostBtn small";
        del.textContent = t("common.delete");
        del.addEventListener("click", () => deleteRegistration(e.mac, del));
        li.append(del);

        espRegistryList.appendChild(li);
      }
    }

    async function deleteRegistration(mac, btn) {
      if (btn) btn.disabled = true;
      try {
        const r = await fetch(`/api/esp/registry/${encodeURIComponent(mac)}`, {
          method: "DELETE",
        });
        if (!r.ok) throw new Error("HTTP " + r.status);
        await refreshEsp();
      } catch (e) {
        logEsp(t("esp.log.deleteFail", { mac: formatMac(mac), e: e.message }), "log-err");
        if (btn) btn.disabled = false;
      }
    }

    async function refreshEsp() {
      try {
        const r = await fetch("/api/esp");
        if (!r.ok) throw new Error("HTTP " + r.status);
        const data = await r.json();
        const d = data.defaults || {};
        espSsid.value = d.wifi_ssid || "";
        // When no host has been saved yet, default to whatever hostname
        // the operator is currently using to reach the dashboard. That
        // way deploying behind people.haqc.ca / a LAN IP / a Tailscale
        // name "just works" without anyone editing streams.yaml. The
        // placeholder always reflects the current origin so it's clear
        // what they'd get by blanking the field.
        const fallbackHost = _suggestIngestHost();
        espHost.value = d.ingest_host || fallbackHost;
        espHost.placeholder = fallbackHost
          ? t("esp.host.ph.auto", { host: fallbackHost })
          : t("esp.host.ph");
        espPort.value = d.ingest_port || 9001;
        // For secret fields we show a placeholder describing whether one
        // is currently set rather than the value itself. Operators leave
        // it empty to keep the existing secret.
        espPass.value = "";
        espPass.placeholder = d.wifi_pass_set
          ? t("esp.pass.ph.set")
          : t("esp.pass.ph.unset");
        // Token is dashboard-managed: surface "configured" / "missing"
        // state and lock the rotate button to a sensible default.
        if (d.ingest_token_set) {
          espTokenState.textContent = t("esp.token.configured");
          espTokenState.className = "pill pill-green";
        } else {
          espTokenState.textContent = t("esp.token.absent");
          espTokenState.className = "pill pill-red";
        }
        espTokenRotate.disabled = false;
        renderCamList(data.cams || []);
        renderRegistryList(data.registered || []);
        installFlashButton(data.firmware);
      } catch (e) {
        logEsp(t("esp.log.espFail", { e: e.message }), "log-err");
      }
    }
    window.__refreshEsp = refreshEsp;

    /**
     * Lazily mount the <esp-web-install-button> custom element the first
     * time the modal is opened with a ready firmware bundle, OR replace
     * it with a clear "build me first" message when the bundle isn't
     * staged on the server side.
     */
    let espWebToolsAttempted = false;
    function installFlashButton(firmwareInfo) {
      espFlashSlot.innerHTML = "";
      if (!firmwareInfo || !firmwareInfo.ready) {
        const msg = document.createElement("span");
        msg.className = "muted small";
        msg.textContent = t("esp.flash.notReady");
        espFlashSlot.appendChild(msg);
        return;
      }
      const btn = document.createElement("esp-web-install-button");
      btn.setAttribute("manifest", firmwareInfo.manifest_url);
      btn.innerHTML = `<button slot="activate" class="primary">${t("esp.flash.btn")}</button>`;
      btn.addEventListener("state-changed", (ev) => {
        const s = ev.detail || {};
        if (s.state) logEsp("flash: " + s.state + (s.message ? " — " + s.message : ""));
        if (s.state === "FINISHED") {
          logEsp(t("esp.log.flashDone"), "log-ok");
        } else if (s.state === "ERROR") {
          logEsp(t("esp.log.flashFail", { m: s.message || t("esp.log.flashErrUnknown") }), "log-err");
        }
      });
      espFlashSlot.appendChild(btn);
      if (!espWebToolsAttempted) {
        espWebToolsAttempted = true;
        // Vendored under static/vendor/esp-web-tools/ so the flasher
        // works offline / behind restrictive proxies (the previous
        // unpkg URL also pinned a version that's been unpublished).
        // Defined as an ES module, hence the dynamic import. See
        // static/vendor/esp-web-tools/README.md for upgrade instructions.
        import("/static/vendor/esp-web-tools/install-button.js")
          .catch((err) => {
            logEsp(t("esp.log.webtoolsFail", { m: err.message }), "log-err");
          });
      }
    }

    espBtn.addEventListener("click", () => {
      espModal.showModal();
      refreshEsp();
    });

    espModal.querySelectorAll('[data-target="espModal"], .cal-close, .cal-cancel')
      .forEach((el) => {
        if (el.closest("#espModal")) {
          el.addEventListener("click", () => espModal.close());
        }
      });

    espSaveBtn.addEventListener("click", async () => {
      const payload = {
        wifi_ssid: espSsid.value.trim(),
        ingest_host: espHost.value.trim(),
        ingest_port: Number(espPort.value) || 9001,
      };
      // Only include secrets when the operator actually typed something,
      // mirroring the server's "leave unchanged when empty" semantics.
      if (espPass.value) payload.wifi_pass = espPass.value;
      // Note: ingest_token is no longer editable from this form — see
      // the rotate button below for regeneration.

      setEspStatus(t("esp.status.saving"));
      espSaveBtn.disabled = true;
      try {
        const r = await fetch("/api/esp", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!r.ok) throw new Error("HTTP " + r.status + " · " + (await r.text()).slice(0, 200));
        setEspStatus(t("esp.status.saved"), "ok");
        await refreshEsp();
      } catch (e) {
        setEspStatus(t("common.failed", { e: e.message }), "err");
      } finally {
        espSaveBtn.disabled = false;
      }
    });

    espTokenRotate.addEventListener("click", async () => {
      // Confirm before rotating: re-provisioning every ESP is real work
      // and an accidental click here would brick the fleet for a few
      // minutes. We list the streams that'll be affected so it's clear.
      const ok = window.confirm(t("esp.confirm.rotate"));
      if (!ok) return;
      setEspStatus(t("esp.status.rotating"));
      espTokenRotate.disabled = true;
      try {
        const r = await fetch("/api/esp/rotate-token", { method: "POST" });
        if (!r.ok) throw new Error("HTTP " + r.status);
        const data = await r.json();
        const affected = (data.affected_streams || []).join(", ") || t("esp.affected.none");
        setEspStatus(t("esp.status.rotated", { affected }), "ok");
        logEsp(t("esp.log.rotated", { affected }), "log-ok");
        logEsp(t("esp.log.rotateHint"), "log-warn");
        await refreshEsp();
      } catch (e) {
        setEspStatus(t("esp.status.rotateFail", { e: e.message }), "err");
      } finally {
        espTokenRotate.disabled = false;
      }
    });

    /**
     * Open the serial port, send our CLI provisioning script, log every
     * reply. We accumulate raw bytes between writes and split on \n so
     * partial frames don't get misinterpreted as errors.
     */
    espProvisionBtn.addEventListener("click", async () => {
      if (!("serial" in navigator)) {
        logEsp(t("esp.log.serialUnavailable"), "log-err");
        return;
      }
      // Pull the script (with secrets) only at click-time so it never
      // sits in DOM/localStorage longer than necessary.
      let commands;
      try {
        const r = await fetch("/api/esp/provisioning-script");
        if (!r.ok) {
          const body = await r.json().catch(() => ({}));
          const missing = (body.detail && body.detail.missing) || [];
          throw new Error(
            missing.length
              ? t("esp.log.configIncompleteMissing", { missing: missing.join(", ") })
              : t("esp.log.configIncomplete"),
          );
        }
        commands = (await r.json()).commands;
      } catch (e) {
        logEsp(t("esp.log.scriptFail", { e: e.message }), "log-err");
        return;
      }

      let port;
      try {
        port = await navigator.serial.requestPort();
      } catch (e) {
        // User dismissed the chooser; that's fine, just bail.
        if (e.name === "NotFoundError") {
          logEsp(t("esp.log.noPort"), "log-rx");
          return;
        }
        logEsp(t("esp.log.requestPortFail", { e: e.message }), "log-err");
        return;
      }

      espProvisionBtn.disabled = true;
      try {
        await port.open({ baudRate: 115200 });
        logEsp(t("esp.log.portOpen"), "log-ok");

        // CRITICAL: force a clean RUN-mode boot before talking to the CLI.
        // On the AI-Thinker auto-reset circuit DTR->IO0 and RTS->EN. Chrome
        // asserts DTR on open() by default, which pulls IO0 LOW = ESP boots
        // into the ROM *download* bootloader, not our app — so every `set`
        // command is silently ignored and NVS is never written (the symptom
        // was `nvs_open failed: NOT_FOUND` on the next boot). Deassert DTR
        // (IO0 high = normal boot) and pulse RTS (EN low->high) to reset into
        // the app. Mirrors esptool's classic hard-reset. Wrapped in try/catch
        // because a few USB-serial drivers don't expose the modem lines.
        try {
          await port.setSignals({ dataTerminalReady: false, requestToSend: true });
          await new Promise((r) => setTimeout(r, 100));
          await port.setSignals({ requestToSend: false });
          logEsp(t("esp.log.resetRun"), "log-rx");
        } catch (sigErr) {
          logEsp(t("esp.log.setSignalsUnsupported", { e: sigErr.message }), "log-rx");
        }

        const enc = new TextEncoder();
        const dec = new TextDecoder();
        const writer = port.writable.getWriter();
        const reader = port.readable.getReader();

        // Background reader: drain bytes into the log continuously so we
        // see boot output, prompts, and ACKs without polling.
        let stopReader = false;
        const readLoop = (async () => {
          let buf = "";
          while (!stopReader) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += dec.decode(value, { stream: true });
            let nl;
            while ((nl = buf.indexOf("\n")) >= 0) {
              const line = buf.slice(0, nl).replace(/\r$/, "");
              buf = buf.slice(nl + 1);
              if (line) logEsp("rx: " + line, "log-rx");
            }
          }
        })();

        // Give the ESP time to clear the ROM boot stage and reach the app's
        // CLI loop before injecting commands. After our reset the banner
        // prints at ~700 ms, then setup() enters joinWifi() which pumps the
        // serial CLI every ~440 ms (even while Wi-Fi is down / NVS empty), so
        // 1.8 s comfortably lands us in a state that reads `set ...` lines.
        await new Promise((r) => setTimeout(r, 1800));

        for (const cmd of commands) {
          // Don't echo secrets back to the operator; mask the value half.
          const safe = cmd.replace(/^(set (?:pass|token)) .*/, "$1 ***");
          logEsp("tx: " + safe, "log-tx");
          await writer.write(enc.encode(cmd + "\n"));
          // Small inter-command delay so the firmware has time to write
          // NVS between commands without buffering bytes mid-CLI parse.
          await new Promise((r) => setTimeout(r, 250));
        }

        // After `reboot` the ESP closes its USB-CDC, which yanks the
        // readable stream; give it a beat then tear everything down.
        await new Promise((r) => setTimeout(r, 800));
        stopReader = true;
        try { reader.releaseLock(); } catch { /* already released by reboot */ }
        try { writer.releaseLock(); } catch { /* idem */ }
        await readLoop.catch(() => {});
        try { await port.close(); } catch { /* port may already be gone */ }
        logEsp(t("esp.log.provSent"), "log-ok");
      } catch (e) {
        logEsp(t("esp.log.provFail", { e: e.message }), "log-err");
        try { await port.close(); } catch { /* noop */ }
      } finally {
        espProvisionBtn.disabled = false;
      }
    });

  }

  // ---- Detection diagnostics modal --------------------------------------

  /**
   * Live diagnostics panel: every ~700 ms it polls the worker's annotated
   * snapshot + a JSON blob with the last frame's blobs/aspect/area/YOLO
   * stats. The GET requests also act as a heartbeat — the worker only
   * produces the diag artefacts while these polls are arriving, so an
   * unattended panel costs zero CPU after a few seconds.
   */
  const diagModal = document.getElementById("diagModal");
  if (diagModal) {
    const diagStreamEl = document.getElementById("diagStream");
    const diagImg = document.getElementById("diagImg");
    const diagStatus = document.getElementById("diagStatus");
    const diagMethodEl = document.getElementById("diagMethod");
    const diagFpsEl = document.getElementById("diagFps");
    const diagResEl = document.getElementById("diagRes");
    const diagBlobsEl = document.getElementById("diagBlobs");
    const diagAmbigEl = document.getElementById("diagAmbig");
    const diagYoloEl = document.getElementById("diagYolo");
    const diagThresholdsEl = document.getElementById("diagThresholds");
    const diagBlobTbody = document.querySelector("#diagBlobTable tbody");

    let diagTimer = null;
    let diagCurrentStream = null;
    let diagInFlight = false;
    const DIAG_POLL_MS = 700;

    function stopDiagPolling() {
      if (diagTimer != null) {
        clearInterval(diagTimer);
        diagTimer = null;
      }
      diagCurrentStream = null;
    }

    function renderDiagJson(data) {
      if (!data || data.available === false) {
        diagStatus.textContent = data && data.reason
          ? t("diag.waitingReason", { reason: data.reason })
          : t("diag.waiting");
        diagStatus.className = "muted small";
        return;
      }
      diagStatus.textContent = t("diag.live", { time: new Date().toLocaleTimeString() });
      diagStatus.className = "small";
      diagMethodEl.textContent = data.method || "—";
      diagFpsEl.textContent = (data.fps != null ? data.fps.toFixed(1) : "—") + " fps";
      diagResEl.textContent = `${data.frame_w}×${data.frame_h} (×${
        data.scale != null ? data.scale.toFixed(2) : "?"
      })`;
      diagBlobsEl.textContent = data.blobs_total != null ? String(data.blobs_total) : "—";
      diagAmbigEl.textContent = data.ambiguous != null ? String(data.ambiguous) : "—";
      diagYoloEl.textContent = `${data.yolo_calls ?? 0} / ${data.yolo_yields ?? 0}`;
      diagThresholdsEl.textContent = data.thresholds
        ? JSON.stringify(data.thresholds, null, 2)
        : "—";

      // Blob detail table. Rebuild from scratch each tick — the row count
      // is small (rarely > 10) so DOM churn doesn't matter.
      const rows = [];
      const blobs = Array.isArray(data.blobs) ? data.blobs : [];
      for (const b of blobs) {
        const tr = document.createElement("tr");
        if (b.ambiguous) tr.classList.add("ambig");
        tr.innerHTML =
          `<td>${b.i}</td>` +
          `<td>${Math.round(b.w)}×${Math.round(b.h)}</td>` +
          `<td>${Math.round(b.area)}</td>` +
          `<td>${(b.aspect ?? 0).toFixed(2)}</td>` +
          `<td>${b.ambiguous ? "ambig" : ""}</td>`;
        rows.push(tr);
      }
      // YOLO-only mode: show detections instead.
      if (!blobs.length && Array.isArray(data.detections) && data.detections.length) {
        for (const d of data.detections) {
          const tr = document.createElement("tr");
          const w = (d.x2 - d.x1) | 0;
          const h = (d.y2 - d.y1) | 0;
          tr.innerHTML =
            `<td>id ${d.track_id}</td>` +
            `<td>${w}×${h}</td>` +
            `<td>${(w * h) | 0}</td>` +
            `<td>${(w / Math.max(h, 1)).toFixed(2)}</td>` +
            `<td>${(d.confidence ?? 0).toFixed(2)}</td>`;
          rows.push(tr);
        }
      }
      diagBlobTbody.replaceChildren(...rows);
    }

    async function pollDiag() {
      if (!diagCurrentStream || diagInFlight) return;
      diagInFlight = true;
      const s = diagCurrentStream;
      const enc = encodeURIComponent(s);
      const ts = Date.now();
      // Image refresh: just bump the cache-buster. The browser keeps the
      // previous frame visible until the new one fully decodes, so we
      // don't get a flicker.
      diagImg.src = `/api/streams/${enc}/diag.jpg?t=${ts}`;
      try {
        const r = await fetch(`/api/streams/${enc}/diag.json?t=${ts}`, {
          cache: "no-store",
        });
        if (!r.ok) throw new Error("HTTP " + r.status);
        const data = await r.json();
        // Guard: user may have switched modals between request and reply.
        if (diagCurrentStream === s) renderDiagJson(data);
      } catch (e) {
        if (diagCurrentStream === s) {
          diagStatus.textContent = t("diag.pollErr", { e: e.message });
          diagStatus.className = "small err";
        }
      } finally {
        diagInFlight = false;
      }
    }

    function openDiag(stream) {
      diagCurrentStream = stream;
      diagStreamEl.textContent = stream;
      diagStatus.textContent = t("diag.connecting");
      diagStatus.className = "muted small";
      diagMethodEl.textContent = "—";
      diagFpsEl.textContent = "—";
      diagResEl.textContent = "—";
      diagBlobsEl.textContent = "—";
      diagAmbigEl.textContent = "—";
      diagYoloEl.textContent = "—";
      diagThresholdsEl.textContent = "—";
      diagBlobTbody.replaceChildren();
      diagImg.src = `/api/streams/${encodeURIComponent(stream)}/diag.jpg?t=${Date.now()}`;
      diagModal.showModal();
      pollDiag(); // fire one immediately so the panel isn't blank for 700 ms
      diagTimer = setInterval(pollDiag, DIAG_POLL_MS);
    }
    // Expose so ensureCard's button click handler (closed over the outer
    // IIFE scope) can call us. Direct reference works because both live
    // in the same module-level closure.
    window.__openDiag = openDiag;

    diagModal.querySelectorAll('[data-target="diagModal"], .cal-close, .cal-cancel')
      .forEach((el) => {
        if (el.closest("#diagModal")) {
          el.addEventListener("click", () => {
            stopDiagPolling();
            diagModal.close();
          });
        }
      });
    // ESC / native dialog close also needs to stop the timer.
    diagModal.addEventListener("close", stopDiagPolling);
  }

  function openDiag(stream) {
    // Re-dispatch to the wired-up implementation. Kept as a top-level
    // function so ensureCard() can reference it via hoisted scope without
    // worrying about the order of definitions.
    if (typeof window.__openDiag === "function") {
      window.__openDiag(stream);
    }
  }

  bootstrap().then(connect);
})();
