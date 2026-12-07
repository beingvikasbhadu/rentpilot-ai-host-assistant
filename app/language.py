"""Language detection, topic (intent) detection and reply templates.

This is the offline draft engine: it needs no API key, costs nothing and always gives the same
answer for the same input, so it is also the fallback when OpenAI is slow or down. With an
OpenAI key set, app/drafts.py asks the model instead and uses these templates only as a fallback.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

LANGUAGES = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "pt": "Portuguese"}
FLAGS = {"en": "🇺🇸", "es": "🇪🇸", "fr": "🇫🇷", "de": "🇩🇪", "pt": "🇧🇷"}

_STOPWORDS = {
    "en": "the and is are you i my to it can where what car please thanks thank hi hello will do be for of a an should if get with this that me",
    "es": "el la los las de que y es por para con una un hola gracias puedo donde coche auto carro manana el tengo esta mi necesito quiero",
    "fr": "le la les de des et est je vous pour une un bonjour merci voiture ou pas avec mon suis vais ai au du",
    "de": "der die das und ist ich sie nicht ein eine mit hallo danke auto wagen wo bitte habe kann den dem mir beim",
    "pt": "o a os as de que e nao um uma ola obrigado obrigada carro onde posso voce com para preciso tem meu estou",
}
_STOP = {lang: set(words.split()) for lang, words in _STOPWORDS.items()}
_HINTS = {"es": "ñ¿¡", "pt": "ãõ", "de": "ßäöü", "fr": "èêëœ"}


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def detect_language(text: str) -> str:
    lower = text.lower()
    words = re.findall(r"[a-z]+", strip_accents(lower))
    scores = {lang: sum(1 for w in words if w in stop) for lang, stop in _STOP.items()}
    for lang, chars in _HINTS.items():
        scores[lang] += 3 * sum(lower.count(c) for c in chars)
    best = max(scores, key=lambda lang: (scores[lang], lang == "en"))
    return best if scores[best] > 0 else "en"


# ---------- intents

# Checked in this order; the first topic with a keyword match wins. "*" at the end = prefix match.
_KEYWORDS = {
    "damage": "scratch*, dent*, accident, crash*, damage*, broken, broke, flat tire, curb, rayado, golpe, dano, danado, accidente, choque, abolladura, pinchazo, dommage*, rayure, bosse, crevaison, unfall, schaden, kratzer, delle, beschadigt*, batida, riscado, amassado, pneu furado",
    "refund": "refund*, money back, charged, overcharged, discount*, cheaper, price, fee, fees, deposit, reembolso, descuento, cobro, cobraron, precio, deposito, rembours*, reduction, remise, frais, caution, ruckerstattung, rabatt, gebuhr*, kaution, preis, desconto, cobranca, preco",
    "cancel": "cancel*, annul*, storn*, cancelamento",
    "extend": "extend*, extension, extra day, another day, keep the car, un dia mas, prolong*, un jour de plus, verlanger*, einen tag langer, langer behalten, estender, prorrogar, mais um dia",
    "late": "late, delay*, running behind, tarde, retraso, retrasad*, retard, verspat*, spater, atrasad*, atraso",
    "pickup": "pick up, pickup, pick-up, collect, where is the car, key, keys, lockbox, recoger, recojo, donde esta, llave, llaves, direccion, recuperer, ou est, cle, cles, adresse, abholen, wo ist, schlussel, retirar, buscar o carro, onde esta, chave, chaves, endereco",
    "return": "return*, drop off, drop-off, dropoff, drop the car, bring back, bring it back, devolver, devolucion, entregar, dejar el coche, rendre, retour, deposer, ramener, zuruckgeben, ruckgabe, abgeben, devolva, devolucao",
    "fuel": "gas, fuel, refuel, tank, tanque, charging, charger, battery, toll, tolls, gasolina, combustible, cargador, peaje, essence, carburant, recharge, chargeur, peage, tanken, benzin, ladekabel, maut, combustivel, carregador, pedagio",
    "thanks": "thank*, gracias, merci, danke, obrigad*, appreciate, perfecto, perfekt, parfait",
}


def _pattern(words: str) -> re.Pattern:
    phrases = [w.strip() for w in words.split(",") if w.strip()]
    parts = [re.escape(p[:-1]) + r"\w*" if p.endswith("*") else re.escape(p) + r"\b" for p in phrases]
    return re.compile(r"\b(?:" + "|".join(parts) + ")")


# Sensitive topics first, then the specific before the general ("return it with a full tank?" is about fuel).
_ORDER = ["damage", "refund", "cancel", "extend", "late", "fuel", "pickup", "return", "thanks"]
_PATTERNS = {intent: _pattern(_KEYWORDS[intent]) for intent in _ORDER}

INTENT_LABELS = {
    "damage": "Damage report", "refund": "Money question", "cancel": "Cancellation", "extend": "Trip extension",
    "late": "Running late", "pickup": "Pickup question", "return": "Return question", "fuel": "Fuel, charging or tolls",
    "thanks": "Thanks", "general": "Other question", "welcome": "Welcome message", "pickup_info": "Pickup instructions",
    "return_reminder": "Return reminder",
}


def detect_intent(text: str) -> tuple[str, float]:
    plain = strip_accents(text.lower())
    for intent, pattern in _PATTERNS.items():
        hits = pattern.findall(plain)
        if hits:
            return intent, round(min(0.95, 0.8 + 0.05 * len(hits)), 2)
    return "general", 0.35


# ---------- dates

_WEEKDAYS = {
    "en": "Mon Tue Wed Thu Fri Sat Sun", "es": "lun mar mié jue vie sáb dom", "fr": "lun. mar. mer. jeu. ven. sam. dim.",
    "de": "Mo. Di. Mi. Do. Fr. Sa. So.", "pt": "seg ter qua qui sex sáb dom",
}
_MONTHS = {
    "en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec", "es": "ene feb mar abr may jun jul ago sept oct nov dic",
    "fr": "janv. févr. mars avr. mai juin juil. août sept. oct. nov. déc.", "de": "Jan. Feb. März Apr. Mai Juni Juli Aug. Sept. Okt. Nov. Dez.",
    "pt": "jan fev mar abr mai jun jul ago set out nov dez",
}


def fmt_when(dt: datetime, lang: str) -> str:
    wd = _WEEKDAYS[lang].split()[dt.weekday()]
    mon = _MONTHS[lang].split()[dt.month - 1]
    if lang == "en":
        return f"{wd}, {mon} {dt.day} at {dt.hour % 12 or 12}:{dt.minute:02d} {'PM' if dt.hour >= 12 else 'AM'}"
    if lang == "es":
        return f"{wd} {dt.day} {mon}, {dt:%H:%M}"
    if lang == "fr":
        return f"{wd} {dt.day} {mon} à {dt.hour}h{dt.minute:02d}"
    if lang == "de":
        return f"{wd}, {dt.day}. {mon}, {dt:%H:%M} Uhr"
    return f"{wd}, {dt.day} {mon}, {dt:%H:%M}"


# ---------- templates

RETURNING = {
    "en": "Great to have you back for trip #{trip_no}! ",
    "es": "¡Qué gusto tenerte de vuelta para tu viaje n.º {trip_no}! ",
    "fr": "Ravi de vous revoir pour votre {trip_no}e voyage ! ",
    "de": "Schön, dass Sie zum {trip_no}. Mal dabei sind! ",
    "pt": "Que bom ter você de volta para a sua {trip_no}ª viagem! ",
}

TEMPLATES: dict[str, dict[str, str]] = {
    "welcome": {
        "en": "Hi {guest}! {back}Thanks for booking the {vehicle}. Your trip runs from {pickup_time} to {return_time}. I'll send pickup instructions the day before. – {host}",
        "es": "¡Hola {guest}! {back}Gracias por reservar el {vehicle}. Tu viaje va del {pickup_time} al {return_time}. Te enviaré las instrucciones de recogida el día anterior. – {host}",
        "fr": "Bonjour {guest} ! {back}Merci d'avoir réservé le véhicule ({vehicle}). Votre voyage va du {pickup_time} au {return_time}. Je vous enverrai les instructions de prise en charge la veille. – {host}",
        "de": "Hallo {guest}! {back}Danke für Ihre Buchung ({vehicle}). Ihre Fahrt geht von {pickup_time} bis {return_time}. Die Abholinfos schicke ich Ihnen am Vortag. – {host}",
        "pt": "Olá {guest}! {back}Obrigado por reservar o {vehicle}. Sua viagem vai de {pickup_time} até {return_time}. Vou enviar as instruções de retirada um dia antes. – {host}",
    },
    "pickup": {
        "en": "Hi {guest}! {back}Your {vehicle} (plate {plate}) will be ready from {pickup_time} at {location}. The keys are in lockbox {lockbox} by the driver's door. Message me here if you need anything. – {host}",
        "es": "¡Hola {guest}! {back}Tu {vehicle} (placa {plate}) estará listo desde el {pickup_time} en {location}. Las llaves están en la caja de seguridad {lockbox}, junto a la puerta del conductor. Escríbeme aquí si necesitas algo. – {host}",
        "fr": "Bonjour {guest} ! {back}Votre véhicule ({vehicle}, plaque {plate}) sera prêt dès le {pickup_time} à {location}. Les clés sont dans la boîte à clés {lockbox}, près de la portière conducteur. Écrivez-moi ici si besoin. – {host}",
        "de": "Hallo {guest}! {back}Ihr {vehicle} (Kennzeichen {plate}) steht ab {pickup_time} bereit: {location}. Die Schlüssel liegen im Schlüsselsafe {lockbox} an der Fahrertür. Schreiben Sie mir hier, wenn Sie etwas brauchen. – {host}",
        "pt": "Olá {guest}! {back}Seu {vehicle} (placa {plate}) estará pronto a partir de {pickup_time} em {location}. As chaves estão no cofre {lockbox}, ao lado da porta do motorista. Me escreva aqui se precisar de algo. – {host}",
    },
    "return": {
        "en": "Hi {guest}! Yes, please return the {vehicle} to {location} by {return_time}. Leave the keys in lockbox {lockbox} and send me a quick photo of the dashboard. Thanks! – {host}",
        "es": "¡Hola {guest}! Sí, por favor devuelve el {vehicle} en {location} antes del {return_time}. Deja las llaves en la caja {lockbox} y mándame una foto del tablero. ¡Gracias! – {host}",
        "fr": "Bonjour {guest} ! Oui, merci de ramener le véhicule ({vehicle}) à {location} avant le {return_time}. Laissez les clés dans la boîte {lockbox} et envoyez-moi une photo du tableau de bord. Merci ! – {host}",
        "de": "Hallo {guest}! Ja, bitte bringen Sie den {vehicle} bis {return_time} zurück: {location}. Legen Sie die Schlüssel in den Schlüsselsafe {lockbox} und schicken Sie mir ein Foto vom Armaturenbrett. Danke! – {host}",
        "pt": "Olá {guest}! Sim, por favor devolva o {vehicle} em {location} até {return_time}. Deixe as chaves no cofre {lockbox} e me mande uma foto do painel. Obrigado! – {host}",
    },
    "return_reminder": {
        "en": "Hi {guest}, a quick reminder: your trip ends {return_time}. Please bring the {vehicle} back to {location}, leave the keys in lockbox {lockbox}, and refuel or recharge to the starting level. Thank you! – {host}",
        "es": "Hola {guest}, un recordatorio: tu viaje termina el {return_time}. Por favor devuelve el {vehicle} en {location}, deja las llaves en la caja {lockbox} y recarga combustible o batería al nivel inicial. ¡Gracias! – {host}",
        "fr": "Bonjour {guest}, petit rappel : votre voyage se termine le {return_time}. Merci de ramener le véhicule à {location}, de laisser les clés dans la boîte {lockbox} et de refaire le plein ou la recharge au niveau de départ. Merci ! – {host}",
        "de": "Hallo {guest}, kurze Erinnerung: Ihre Fahrt endet am {return_time}. Bitte bringen Sie den {vehicle} zurück ({location}), legen Sie die Schlüssel in den Schlüsselsafe {lockbox} und tanken bzw. laden Sie auf den Anfangsstand. Danke! – {host}",
        "pt": "Olá {guest}, um lembrete: sua viagem termina em {return_time}. Por favor, devolva o {vehicle} em {location}, deixe as chaves no cofre {lockbox} e reabasteça ou recarregue até o nível inicial. Obrigado! – {host}",
    },
    "late": {
        "en": "No problem, {guest}, thanks for letting me know! For returns there is a {grace}-minute grace period; after that it is ${late_fee} per hour. Safe travels! – {host}",
        "es": "¡Sin problema, {guest}, gracias por avisar! Para la devolución hay {grace} minutos de cortesía; después se cobran ${late_fee} por hora. ¡Buen viaje! – {host}",
        "fr": "Pas de souci, {guest}, merci de me prévenir ! Pour le retour, il y a {grace} minutes de tolérance ; ensuite, c'est {late_fee} $ par heure. Bonne route ! – {host}",
        "de": "Kein Problem, {guest}, danke für die Info! Bei der Rückgabe gibt es {grace} Minuten Kulanz, danach kostet jede Stunde {late_fee} $. Gute Fahrt! – {host}",
        "pt": "Sem problemas, {guest}, obrigado por avisar! Na devolução há {grace} minutos de tolerância; depois disso, são US$ {late_fee} por hora. Boa viagem! – {host}",
    },
    "fuel": {
        "en": "Hi {guest}! Please return the {vehicle} with the same fuel or charge level as at pickup. Tolls are billed to you after the trip at cost, with no extra fee. – {host}",
        "es": "¡Hola {guest}! Por favor devuelve el {vehicle} con el mismo nivel de combustible o batería que al recogerlo. Los peajes se cobran después del viaje a precio de costo, sin recargo. – {host}",
        "fr": "Bonjour {guest} ! Merci de rendre le véhicule ({vehicle}) avec le même niveau de carburant ou de batterie qu'au départ. Les péages vous sont refacturés après le voyage, au prix coûtant. – {host}",
        "de": "Hallo {guest}! Bitte geben Sie den {vehicle} mit demselben Tank- bzw. Akkustand zurück wie bei der Abholung. Mautgebühren werden nach der Fahrt zum Selbstkostenpreis berechnet. – {host}",
        "pt": "Olá {guest}! Por favor, devolva o {vehicle} com o mesmo nível de combustível ou bateria da retirada. Os pedágios são cobrados depois da viagem pelo valor exato, sem taxa extra. – {host}",
    },
    "thanks": {
        "en": "You're welcome, {guest}! Enjoy the trip. – {host}",
        "es": "¡De nada, {guest}! Disfruta el viaje. – {host}",
        "fr": "Avec plaisir, {guest} ! Bon voyage. – {host}",
        "de": "Gern geschehen, {guest}! Gute Fahrt. – {host}",
        "pt": "Por nada, {guest}! Aproveite a viagem. – {host}",
    },
    "damage": {
        "en": "Thanks for telling me right away, {guest}. Are you safe? Please send a few photos of the damage and tell me where it happened. I'll review them and get back to you shortly. – {host}",
        "es": "Gracias por avisarme enseguida, {guest}. ¿Estás bien? Envíame algunas fotos del daño y dime dónde ocurrió. Las revisaré y te respondo en breve. – {host}",
        "fr": "Merci de me prévenir tout de suite, {guest}. Tout va bien ? Envoyez-moi quelques photos des dégâts et dites-moi où c'est arrivé. Je reviens vers vous rapidement. – {host}",
        "de": "Danke, dass Sie sich sofort melden, {guest}. Ist alles in Ordnung? Schicken Sie mir bitte ein paar Fotos vom Schaden und sagen Sie mir, wo es passiert ist. Ich melde mich gleich. – {host}",
        "pt": "Obrigado por avisar logo, {guest}. Está tudo bem? Me envie algumas fotos do dano e diga onde aconteceu. Vou analisar e te respondo em breve. – {host}",
    },
    "refund": {
        "en": "Hi {guest}, thanks for your message. Let me check the details of your trip and I'll get back to you shortly. – {host}",
        "es": "Hola {guest}, gracias por tu mensaje. Déjame revisar los detalles de tu viaje y te respondo en breve. – {host}",
        "fr": "Bonjour {guest}, merci pour votre message. Je vérifie les détails de votre voyage et je reviens vers vous rapidement. – {host}",
        "de": "Hallo {guest}, danke für Ihre Nachricht. Ich prüfe die Details Ihrer Fahrt und melde mich gleich. – {host}",
        "pt": "Olá {guest}, obrigado pela mensagem. Vou verificar os detalhes da sua viagem e te respondo em breve. – {host}",
    },
    "cancel": {
        "en": "Hi {guest}, sorry to hear your plans changed. You can cancel from your trip page in the app; the refund follows the platform's cancellation policy. Let me know if I can help. – {host}",
        "es": "Hola {guest}, siento que cambiaran tus planes. Puedes cancelar desde la página de tu viaje en la app; el reembolso sigue la política de cancelación de la plataforma. Avísame si puedo ayudarte. – {host}",
        "fr": "Bonjour {guest}, désolé que vos plans aient changé. Vous pouvez annuler depuis la page de votre voyage dans l'application ; le remboursement suit la politique d'annulation de la plateforme. – {host}",
        "de": "Hallo {guest}, schade, dass sich Ihre Pläne geändert haben. Sie können auf der Seite Ihrer Fahrt in der App stornieren; die Erstattung richtet sich nach den Stornobedingungen der Plattform. – {host}",
        "pt": "Olá {guest}, que pena que seus planos mudaram. Você pode cancelar pela página da viagem no app; o reembolso segue a política de cancelamento da plataforma. – {host}",
    },
    "extend_free": {
        "en": "Hi {guest}! Good news: the {vehicle} is free after your trip, so I can extend it. Please send an extension request in the app and I'll approve it. – {host}",
        "es": "¡Hola {guest}! Buenas noticias: el {vehicle} está libre después de tu viaje, así que puedo extenderlo. Envía una solicitud de extensión en la app y la apruebo. – {host}",
        "fr": "Bonjour {guest} ! Bonne nouvelle : le véhicule ({vehicle}) est libre après votre voyage, je peux donc le prolonger. Envoyez une demande de prolongation dans l'application et je l'accepterai. – {host}",
        "de": "Hallo {guest}! Gute Nachricht: Der {vehicle} ist nach Ihrer Fahrt frei, ich kann also verlängern. Schicken Sie mir einfach eine Verlängerungsanfrage in der App, dann bestätige ich sie. – {host}",
        "pt": "Olá {guest}! Boa notícia: o {vehicle} está livre depois da sua viagem, então posso estender. Envie um pedido de extensão no app e eu aprovo. – {host}",
    },
    "extend_until": {
        "en": "Hi {guest}! The {vehicle} is free until {free_until}, so I can extend your trip up to then. Please send an extension request in the app and I'll approve it. – {host}",
        "es": "¡Hola {guest}! El {vehicle} está libre hasta el {free_until}, así que puedo extender tu viaje hasta entonces. Envía una solicitud de extensión en la app y la apruebo. – {host}",
        "fr": "Bonjour {guest} ! Le véhicule ({vehicle}) est libre jusqu'au {free_until}, je peux donc prolonger votre voyage jusque-là. Envoyez une demande de prolongation dans l'application. – {host}",
        "de": "Hallo {guest}! Der {vehicle} ist bis {free_until} frei, so lange kann ich Ihre Fahrt verlängern. Schicken Sie mir einfach eine Verlängerungsanfrage in der App. – {host}",
        "pt": "Olá {guest}! O {vehicle} está livre até {free_until}, então posso estender sua viagem até lá. Envie um pedido de extensão no app e eu aprovo. – {host}",
    },
    "extend_busy": {
        "en": "Hi {guest}, sorry! The {vehicle} is booked right after your trip, so I can't extend it this time. – {host}",
        "es": "Hola {guest}, ¡lo siento! El {vehicle} está reservado justo después de tu viaje, así que esta vez no puedo extenderlo. – {host}",
        "fr": "Bonjour {guest}, désolé ! Le véhicule ({vehicle}) est réservé juste après votre voyage, je ne peux donc pas le prolonger cette fois. – {host}",
        "de": "Hallo {guest}, leider ist der {vehicle} direkt nach Ihrer Fahrt schon gebucht, daher kann ich diesmal nicht verlängern. – {host}",
        "pt": "Olá {guest}, desculpe! O {vehicle} está reservado logo depois da sua viagem, então desta vez não consigo estender. – {host}",
    },
    "general": {
        "en": "Hi {guest}, thanks for your message! I'll get back to you shortly. – {host}",
        "es": "Hola {guest}, ¡gracias por tu mensaje! Te respondo en breve. – {host}",
        "fr": "Bonjour {guest}, merci pour votre message ! Je reviens vers vous rapidement. – {host}",
        "de": "Hallo {guest}, danke für Ihre Nachricht! Ich melde mich gleich. – {host}",
        "pt": "Olá {guest}, obrigado pela mensagem! Te respondo em breve. – {host}",
    },
}


def render(template: str, lang: str, ctx: dict, with_back: bool = False) -> str:
    """Fill a template for one language. Dates are formatted for that language."""
    values = dict(ctx)
    values["pickup_time"] = fmt_when(ctx["start"], lang)
    values["return_time"] = fmt_when(ctx["end"], lang)
    if ctx.get("free_until"):
        values["free_until"] = fmt_when(ctx["free_until"], lang)
    values["back"] = RETURNING[lang].format(trip_no=ctx["trip_no"]) if with_back and ctx["trip_no"] > 1 else ""
    return TEMPLATES[template][lang].format(**values)
