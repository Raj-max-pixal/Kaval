"""Every sentence the chat can say: (English, Tamil, Tanglish).

Values come from the analysis tools and are filled in by code. All three versions
of a line must use the same {names}; test_chat.py checks this.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from backend.db.models import ChatLanguage

COLUMN = {ChatLanguage.EN: 0, ChatLanguage.TA: 1, ChatLanguage.TANGLISH: 2}

TEXT: dict[str, tuple[str, str, str]] = {
    # --- Calls
    "night_calls": (
        "{phone}: {count} voice calls between {start} and {end}.",
        "{phone}: {start} முதல் {end} வரை {count} குரல் அழைப்புகள்.",
        "{phone}: {start} to {end} kulla {count} voice calls irukku."),
    "top_contacts": (
        "Top {shown} contacts of {phone} ({calls} voice calls in total):",
        "{phone} அதிகம் பேசிய முதல் {shown} எண்கள் (மொத்தம் {calls} குரல் அழைப்புகள்):",
        "{phone} adhigama pesina top {shown} numbers (motham {calls} voice calls):"),
    "contact": (
        "{n}. {phone}: {calls} calls, {duration}",
        "{n}. {phone}: {calls} அழைப்புகள், {duration}",
        "{n}. {phone}: {calls} calls, {duration}"),
    "busiest_days": (
        "Busiest days of {phone}:", "{phone} அதிக அழைப்புகள் உள்ள நாட்கள்:", "{phone} adhiga calls irukkura naal:"),
    "day": ("{n}. {date}: {calls} voice calls", "{n}. {date}: {calls} குரல் அழைப்புகள்", "{n}. {date}: {calls} voice calls"),
    "first_call": ("First call of {phone}: {call}", "{phone} முதல் அழைப்பு: {call}", "{phone} mudhal call: {call}"),
    "last_call": ("Last call of {phone}: {call}", "{phone} கடைசி அழைப்பு: {call}", "{phone} kadaisi call: {call}"),
    "unique_repeat": (
        "{phone} spoke with {contacts} numbers: {once} only once, {repeat} more than once.",
        "{phone} மொத்தம் {contacts} எண்களுடன் பேசியுள்ளது: {once} எண்கள் ஒரு முறை மட்டும், {repeat} எண்கள் பலமுறை.",
        "{phone} motham {contacts} numbers kooda pesirukku: {once} numbers oru thadava mattum, {repeat} numbers pala thadava."),
    "most_repeated": ("Most repeated contacts:", "அதிக முறை பேசிய எண்கள்:", "Adhiga thadava pesina numbers:"),
    "spikes": (
        "{phone}: {count} days with unusually many calls. Daily average {average}; a day counts from {threshold} calls.",
        "{phone}: வழக்கத்தை விட அதிக அழைப்புகள் உள்ள நாட்கள் {count}. தினசரி சராசரி {average}; {threshold} அழைப்புகளிலிருந்து கணக்கிடப்படும்.",
        "{phone}: vazhakkatha vida adhiga calls irukkura naal {count}. Daily average {average}; {threshold} calls la irundhu count aagum."),
    "forwarding": (
        "{phone}: {count} call-forwarding records.", "{phone}: {count} அழைப்பு திருப்பி விடப்பட்ட (call forward) பதிவுகள்.",
        "{phone}: {count} call forwarding records irukku."),
    "forwarded": (
        "{at}: call from {other} forwarded to {to}", "{at}: {other} அழைப்பு {to} எண்ணுக்கு திருப்பி விடப்பட்டது",
        "{at}: {other} call {to} number ku forward aagirukku"),
    "calls_between": (
        "{phone} and {contact}: {calls} voice calls, {duration}, from {first} to {last} (CDR of {target}).",
        "{phone} மற்றும் {contact}: {calls} குரல் அழைப்புகள், {duration}, {first} முதல் {last} வரை ({target} CDR).",
        "{phone} um {contact} um: {calls} voice calls, {duration}, {first} la irundhu {last} varai ({target} CDR)."),
    "no_calls_between": (
        "No voice calls between {phone} and {contact} in the CDRs of this case.",
        "இந்த வழக்கின் CDR-களில் {phone} மற்றும் {contact} இடையே குரல் அழைப்புகள் இல்லை.",
        "Indha case CDR la {phone} um {contact} um naduvula voice calls illa."),
    "call_out": ("{at}: {phone} called {other}, {duration}", "{at}: {phone} → {other} அழைப்பு, {duration}",
                 "{at}: {phone} la irundhu {other} ku call, {duration}"),
    "call_in": ("{at}: {other} called {phone}, {duration}", "{at}: {other} → {phone} அழைப்பு, {duration}",
                "{at}: {other} la irundhu {phone} ku call, {duration}"),
    "seconds": ("{s} sec", "{s} வினாடி", "{s} sec"),
    "minutes": ("{m} min {s} sec", "{m} நிமிடம் {s} வினாடி", "{m} min {s} sec"),
    "before": ("{m} min before", "{m} நிமிடம் முன்", "{m} min munnadi"),
    "after": ("{m} min after", "{m} நிமிடம் பின்", "{m} min apram"),
    "none": ("none", "இல்லை", "illa"),

    # --- Money
    "rapid": (
        "{count} credits were mostly moved out within {minutes} minutes (credit of ₹{least} or more, at least {share}% moved out).",
        "{minutes} நிமிடங்களுக்குள் பெரும்பகுதி வெளியே அனுப்பப்பட்ட வரவுகள்: {count} (₹{least} அல்லது அதற்கு மேற்பட்ட வரவு, குறைந்தது {share}% வெளியேறியது).",
        "{minutes} nimishathukulla periya pangu veliya pona credits: {count} (₹{least} ku mela credit, {share}% ku mela veliya ponadhu)."),
    "rapid_item": (
        "{n}. Account {account}: ₹{credit} credited at {at}; ₹{out} ({share}%) moved out within {minutes} minutes.",
        "{n}. கணக்கு {account}: {at} அன்று ₹{credit} வரவு; ₹{out} ({share}%) {minutes} நிமிடங்களில் வெளியேறியது.",
        "{n}. Account {account}: {at} la ₹{credit} credit; ₹{out} ({share}%) {minutes} nimishathula veliya pochu."),
    "round": (
        "{count} transactions are exact multiples of ₹{unit}.", "₹{unit}-இன் சரியான மடங்காக உள்ள பரிவர்த்தனைகள்: {count}.",
        "₹{unit} oda exact multiple ah irukkura transactions: {count}."),
    "paid_to": ("Account {account} paid {count} parties. Largest totals:", "{account} கணக்கிலிருந்து பணம் பெற்றவர்கள்: {count}. அதிகத் தொகைகள்:",
                "{account} account la irundhu {count} per ku panam poirukku. Periya amounts:"),
    "received_from": ("Account {account} received money from {count} parties. Largest totals:",
                      "{account} கணக்கிற்குப் பணம் அனுப்பியவர்கள்: {count}. அதிகத் தொகைகள்:",
                      "{account} account ku {count} per kitta irundhu panam vandhirukku. Periya amounts:"),
    "payee": ("{n}. {other}: ₹{amount} (transactions: {count})", "{n}. {other}: ₹{amount} (பரிவர்த்தனைகள்: {count})",
              "{n}. {other}: ₹{amount} (transactions: {count})"),
    "txn_in": ("{at}: ₹{amount} credited to {account} from {other}", "{at}: {account} கணக்கில் ₹{amount} வரவு, அனுப்பியவர் {other}",
               "{at}: {account} la ₹{amount} credit, {other} kitta irundhu"),
    "txn_out": ("{at}: ₹{amount} debited from {account} to {other}", "{at}: {account} கணக்கிலிருந்து ₹{amount} பற்று, பெற்றவர் {other}",
                "{at}: {account} la irundhu ₹{amount} debit, {other} ku"),
    "no_time": ("{date} (time not in statement)", "{date} (நேரம் அறிக்கையில் இல்லை)", "{date} (time statement la illa)"),
    "unnamed": ("(not recorded)", "(பதிவில் இல்லை)", "(record la illa)"),
    "date_only": (
        "{count} transactions have no clock time, so they could not be checked.",
        "{count} பரிவர்த்தனைகளில் நேரம் இல்லை; எனவே அவற்றைச் சரிபார்க்க முடியவில்லை.",
        "{count} transactions la time illa, adhanala avanga check panna mudiyala."),
    "balance": (
        "Balance of account {account} as of {date}: ₹{amount}, printed on the last transaction up to that day ({at}).",
        "{date} நிலவரப்படி {account} கணக்கின் இருப்பு: ₹{amount}. அந்த நாள் வரையிலான கடைசி பரிவர்த்தனையில் ({at}) உள்ள தொகை.",
        "{date} varaikkum {account} account balance: ₹{amount}. Andha naal varai kadaisi transaction la ({at}) irukkura amount."),
    "call_to_cash": (
        "{count} transactions have a call by a linked phone within {minutes} minutes before or after.",
        "இணைக்கப்பட்ட எண்ணின் அழைப்பு {minutes} நிமிடங்களுக்குள் (முன் அல்லது பின்) உள்ள பரிவர்த்தனைகள்: {count}.",
        "Link aana number oda call {minutes} nimishathukulla (munnadi illa apram) irukkura transactions: {count}."),
    "call_near": ("   {when}: {call}", "   {when}: {call}", "   {when}: {call}"),
    "ip_open": (
        "   Internet session open at that time: {phone}, IP {ip}, port {port}",
        "   அந்த நேரத்தில் இருந்த இணைய அமர்வு: {phone}, IP {ip}, port {port}",
        "   Andha time la irundha internet session: {phone}, IP {ip}, port {port}"),
    "links_unconfirmed": (
        "{count} phone-account links used here are suggestions you have not confirmed yet.",
        "இங்கு பயன்படுத்தப்பட்ட {count} எண்-கணக்கு இணைப்புகள் நீங்கள் இன்னும் உறுதி செய்யாத பரிந்துரைகள்.",
        "Inga use aana {count} phone-account links neenga innum confirm pannadha suggestions."),
    "no_links": (
        "No phone is linked to a bank account or UPI ID in this case, so calls and transfers cannot be matched.",
        "இந்த வழக்கில் எந்த எண்ணும் வங்கிக் கணக்கு அல்லது UPI-யுடன் இணைக்கப்படவில்லை; எனவே அழைப்புகளையும் பரிமாற்றங்களையும் பொருத்த முடியாது.",
        "Indha case la endha number um bank account illa UPI kooda link aagala, adhanala calls um transfers um match panna mudiyadhu."),

    "no_link_for": ("No account or UPI ID is linked to {phone} in this case.", "இந்த வழக்கில் {phone} எண்ணுடன் எந்தக் கணக்கும் UPI-யும் இணைக்கப்படவில்லை.",
                    "Indha case la {phone} kooda endha account um UPI um link aagala."),

    # --- Links, timeline, records, other cases
    "links": ("{count} phone-account links:", "{count} எண்-கணக்கு இணைப்புகள்:", "{count} phone-account links:"),
    "link": ("{n}. {phone} ↔ {other}: {status}, basis: {basis}", "{n}. {phone} ↔ {other}: {status}, அடிப்படை: {basis}",
             "{n}. {phone} ↔ {other}: {status}, basis: {basis}"),
    "SUGGESTED": ("not confirmed", "உறுதி செய்யப்படவில்லை", "confirm pannala"),
    "CONFIRMED": ("confirmed by IO", "IO உறுதி செய்தது", "IO confirm pannitaanga"),
    "REJECTED": ("rejected by IO", "IO நிராகரித்தது", "IO reject pannitaanga"),
    "CAF_KYC": ("bank's registered mobile and name match the CAF", "வங்கியில் பதிவான எண்ணும் பெயரும் CAF-உடன் பொருந்துகின்றன",
                "bank registered mobile um name um CAF kooda match aagudhu"),
    "UPI_MATCH": ("UPI ID contains the phone number", "UPI ID-யில் அந்த எண் உள்ளது", "UPI ID la andha number irukku"),
    "IO_CONFIRMED": ("confirmed by IO", "IO உறுதி செய்தது", "IO confirm pannitaanga"),
    "timeline": ("Events in time order, {start} to {end}:", "நேர வரிசையில் நிகழ்வுகள், {start} முதல் {end} வரை:",
                 "Time order la events, {start} la irundhu {end} varai:"),
    "timeline_matched": (
        "Transactions with calls close in time, in order:", "அருகில் அழைப்புகள் உள்ள பரிவர்த்தனைகள், நேர வரிசையில்:",
        "Pakkathula calls irukkura transactions, time order la:"),
    "session": ("{at}: internet session of {phone}, IP {ip}, port {port}", "{at}: {phone} இணைய அமர்வு, IP {ip}, port {port}",
                "{at}: {phone} internet session, IP {ip}, port {port}"),
    "sms": ("{at}: SMS, {phone} and {other}", "{at}: SMS, {phone} மற்றும் {other}", "{at}: SMS, {phone} um {other} um"),
    "records": ("Records in this case:", "இந்த வழக்கில் உள்ள பதிவுகள்:", "Indha case la irukkura records:"),
    "record": ("{type} of {value}: {first} to {last}, {rows} rows", "{type} {value}: {first} முதல் {last} வரை, {rows} வரிசைகள்",
               "{type} {value}: {first} la irundhu {last} varai, {rows} rows"),
    "caf": ("CAF: {rows} subscriber records", "CAF: {rows} சந்தாதாரர் பதிவுகள்", "CAF: {rows} subscriber records"),
    "CDR": ("Call records (CDR)", "அழைப்புப் பதிவு (CDR)", "Call records (CDR)"),
    "IPDR": ("Internet records (IPDR)", "இணையப் பதிவு (IPDR)", "Internet records (IPDR)"),
    "BANK_STATEMENT": ("Bank statement", "வங்கி அறிக்கை", "Bank statement"),
    "shared": (
        "{count} identifiers in this case also appear in your other cases:",
        "இந்த வழக்கின் {count} அடையாளங்கள் உங்கள் மற்ற வழக்குகளிலும் உள்ளன:",
        "Indha case la irukkura {count} identifiers unga vera cases la yum irukku:"),
    "not_shared": (
        "No identifier in this case was found in your other cases.", "இந்த வழக்கின் எந்த அடையாளமும் உங்கள் மற்ற வழக்குகளில் இல்லை.",
        "Indha case identifiers edhuvum unga vera cases la illa."),
    "entity_not_shared": (
        "{value} was not found in your other cases.", "{value} உங்கள் மற்ற வழக்குகளில் இல்லை.", "{value} unga vera cases la illa."),
    "shared_item": ("{n}. {type} {value}, cases {cases}: {strength}", "{n}. {type} {value}, வழக்குகள் {cases}: {strength}",
                    "{n}. {type} {value}, cases {cases}: {strength}"),
    "STRONG": ("strong link, verify who used it", "வலுவான தொடர்பு; யார் பயன்படுத்தியது எனச் சரிபார்க்கவும்",
               "strong link, yaar use pannaanga nu verify pannunga"),
    "IP_NEEDS_PORT_AND_TIME": (
        "WEAK evidence: many people can share one public IP; ask the operator with the port and time",
        "பலவீனமான ஆதாரம்: ஒரே public IP-யைப் பலர் பயன்படுத்தலாம்; port மற்றும் நேரத்துடன் நிறுவனத்திடம் கேட்கவும்",
        "WEAK evidence: ore public IP pala per use pannalaam; port um time um kuduthu operator kitta kelunga"),
    "SHARED_DESTINATION": ("WEAK evidence: both contacted this server", "பலவீனமான ஆதாரம்: இரண்டும் இந்த server-ஐத் தொடர்புகொண்டன",
                           "WEAK evidence: rendum indha server ah contact pannirukku"),
    "PARTLY_HIDDEN_ACCOUNT": ("WEAK evidence: part of the number is hidden", "பலவீனமான ஆதாரம்: எண்ணின் ஒரு பகுதி மறைக்கப்பட்டுள்ளது",
                              "WEAK evidence: number la konjam maranju irukku"),
    "harmless": (
        "{count} harmless overlaps (such as bank SMS senders and DNS servers) are not listed.",
        "பாதிப்பில்லாத {count} பொதுவான ஒற்றுமைகள் (வங்கி SMS அனுப்புநர், DNS server போன்றவை) பட்டியலிடப்படவில்லை.",
        "{count} harmless overlaps (bank SMS sender, DNS server maadhiri) list la illa."),

    # --- Profile
    "profile": ("What the records of this case say about {type} {value}:", "{type} {value} பற்றி இந்த வழக்கின் பதிவுகள்:",
                "{type} {value} pathi indha case records solradhu:"),
    "PHONE": ("phone", "தொலைபேசி எண்", "phone"),
    "IMEI": ("IMEI", "IMEI", "IMEI"), "IMSI": ("IMSI", "IMSI", "IMSI"), "IP": ("IP", "IP", "IP"), "UPI": ("UPI", "UPI", "UPI"),
    "EMAIL": ("email", "மின்னஞ்சல்", "email"), "BANK_ACCOUNT": ("bank account", "வங்கிக் கணக்கு", "bank account"),
    "subscriber": ("Subscriber in the CAF: {name}, operator {operator}, activated {date}",
                   "CAF-இல் உள்ள சந்தாதாரர்: {name}, நிறுவனம் {operator}, செயல்படுத்திய நாள் {date}",
                   "CAF la irukkura subscriber: {name}, operator {operator}, activate aana naal {date}"),
    "alternate_of": ("Alternate number of {name} in the CAF", "CAF-இல் {name} என்பவரின் மாற்று எண்", "CAF la {name} oda alternate number"),
    "own_calls": ("Own CDR: {calls} voice calls, {night} of them between {start} and {end}",
                  "சொந்த CDR: {calls} குரல் அழைப்புகள்; {start} முதல் {end} வரை {night}",
                  "Own CDR: {calls} voice calls, {start} to {end} kulla {night}"),
    "in_cdr": ("In the CDR of {target}: {calls} voice calls, {first} to {last}", "{target} CDR-இல்: {calls} குரல் அழைப்புகள், {first} முதல் {last} வரை",
               "{target} CDR la: {calls} voice calls, {first} la irundhu {last} varai"),
    "used_with": ("{type} {value}: {rows} records, {first} to {last}", "{type} {value}: {rows} பதிவுகள், {first} முதல் {last} வரை",
                  "{type} {value}: {rows} records, {first} la irundhu {last} varai"),
    "credits": ("Statement of {account} ({holder}): {count} credits, ₹{amount}, {first} to {last}",
                "{account} ({holder}) அறிக்கை: {count} வரவுகள், ₹{amount}, {first} முதல் {last} வரை",
                "{account} ({holder}) statement: {count} credits, ₹{amount}, {first} la irundhu {last} varai"),
    "debits": ("Statement of {account} ({holder}): {count} debits, ₹{amount}, {first} to {last}",
               "{account} ({holder}) அறிக்கை: {count} பற்றுகள், ₹{amount}, {first} முதல் {last} வரை",
               "{account} ({holder}) statement: {count} debits, ₹{amount}, {first} la irundhu {last} varai"),
    "rapid_count": ("Credits moved out quickly: {count}", "வேகமாக வெளியேறிய வரவுகள்: {count}", "Seekiram veliya pona credits: {count}"),

    # --- Not available
    "not_available": ("NOT AVAILABLE in the records of this case.", "இந்த வழக்கின் பதிவுகளில் இல்லை.", "Indha case records la ILLA."),
    "absent_CHAT_APPS": (
        "Messages from WhatsApp or other apps are not part of CDR, IPDR, CAF or bank records.",
        "WhatsApp போன்ற செயலிகளின் செய்திகள் CDR, IPDR, CAF அல்லது வங்கிப் பதிவுகளில் இருக்காது.",
        "WhatsApp maadhiri app messages CDR, IPDR, CAF, bank records la irukkaadhu."),
    "absent_CALL_CONTENT": (
        "A CDR shows who called, when and for how long. It has no recording and no spoken words.",
        "யார், எப்போது, எவ்வளவு நேரம் பேசினார் என்பதை மட்டுமே CDR காட்டும். பேசிய உரையோ ஒலிப்பதிவோ அதில் இல்லை.",
        "CDR la yaar, eppo, evlo neram pesinaanga nu mattum dhaan irukkum. Recording illa pesina vaarthai irukkaadhu."),
    "absent_MESSAGE_TEXT": (
        "A CDR shows that an SMS was sent, not what it said.", "SMS அனுப்பப்பட்டதை மட்டுமே CDR காட்டும்; அதன் உரையைக் காட்டாது.",
        "SMS anuppinadhu mattum dhaan CDR la theriyum, adhula enna ezhudhirundhuchu nu theriyaadhu."),
    "absent_CCTV": ("The records contain no video.", "பதிவுகளில் வீடியோ எதுவும் இல்லை.", "Records la video edhuvum illa."),
    "absent_LIVE_LOCATION": (
        "The records are about past calls. They cannot show where a phone is now.",
        "பதிவுகள் கடந்த கால அழைப்புகளைப் பற்றியவை. ஒரு எண் இப்போது எங்கே உள்ளது என்பதை அவை காட்டாது.",
        "Records pazhaya calls pathi dhaan. Phone ippo enga irukku nu kaatta mudiyaadhu."),
    "absent_PASSWORDS": ("The records contain no passwords, PINs or OTPs.", "பதிவுகளில் கடவுச்சொல், PIN அல்லது OTP இல்லை.",
                         "Records la password, PIN, OTP edhuvum illa."),
    "absent_OTHER": (
        "This is not something the parsed files of this case contain.", "இது இந்த வழக்கில் படிக்கப்பட்ட கோப்புகளில் இல்லாத தகவல்.",
        "Idhu indha case la parse panna files la illaadha thagaval."),
    "no_records": ("This case has no parsed {type}.", "இந்த வழக்கில் படிக்கப்பட்ட {type} இல்லை.", "Indha case la parse panna {type} illa."),
    "no_record_for": ("This case has no {type} for {value}. It has: {have}.", "இந்த வழக்கில் {value} எண்ணுக்கான {type} இல்லை. உள்ளவை: {have}.",
                      "Indha case la {value} ku {type} illa. Irukkuradhu: {have}."),
    "outside": ("The {type} of {value} covers {first} to {last} only. Asked: {asked}.",
                "{value} {type} {first} முதல் {last} வரை மட்டுமே உள்ளது. கேட்டது: {asked}.",
                "{value} {type} {first} la irundhu {last} varai mattum dhaan irukku. Kettadhu: {asked}."),
    "partly_outside": ("Note: the {type} of {value} covers {first} to {last} only.", "குறிப்பு: {value} {type} {first} முதல் {last} வரை மட்டுமே உள்ளது.",
                       "Note: {value} {type} {first} la irundhu {last} varai mattum dhaan."),
    "no_balance": ("The statement prints no balance for that day.", "அந்த நாளுக்கான இருப்பு அறிக்கையில் இல்லை.", "Andha naal balance statement la illa."),
    "entity_unknown": ("{value} does not appear in any record of this case.", "{value} இந்த வழக்கின் எந்தப் பதிவிலும் இல்லை.",
                       "{value} indha case oda endha record la yum illa."),
    "searched": ("Records checked:", "சரிபார்த்த பதிவுகள்:", "Check panna records:"),

    # --- Conversation
    "for_dates": ("Only {start} to {end}:", "{start} முதல் {end} வரை மட்டும்:", "{start} la irundhu {end} varai mattum:"),
    "for_phone": ("Only calls of {phone}:", "{phone} அழைப்புகள் மட்டும்:", "{phone} calls mattum:"),
    "for_account": ("Only account {account}:", "{account} கணக்கு மட்டும்:", "{account} account mattum:"),
    "more": ("… and {count} more. Open the full list to see them.", "… மேலும் {count}. முழுப் பட்டியலில் காணலாம்.", "… innum {count} irukku. Full list la paarunga."),
    "more_events": ("… and more. Open the Timeline to see all of them.", "… மேலும் உள்ளன. அனைத்தையும் Timeline-இல் காணலாம்.",
                    "… innum irukku. Ellathayum Timeline la paarunga."),
    "not_applied": ("Note: this part of the question was not applied to the answer: {what}.",
                    "குறிப்பு: கேள்வியின் இந்தப் பகுதி பதிலில் பயன்படுத்தப்படவில்லை: {what}.",
                    "Note: kelvi la indha pagudhi answer la use aagala: {what}."),
    "need_PHONE": ("Which phone number? Please write it in the question.", "எந்தத் தொலைபேசி எண்? கேள்வியில் குறிப்பிடவும்.", "Endha phone number? Kelvi la ezhudhunga."),
    "need_BANK_ACCOUNT": ("Which bank account? Please write it in the question.", "எந்த வங்கிக் கணக்கு? கேள்வியில் குறிப்பிடவும்.",
                          "Endha bank account? Kelvi la ezhudhunga."),
    "need_ANY": ("Which phone number, account, UPI ID, IMEI or IP? Please write it in the question.",
                 "எந்த எண், கணக்கு, UPI, IMEI அல்லது IP? கேள்வியில் குறிப்பிடவும்.", "Endha number, account, UPI, IMEI illa IP? Kelvi la ezhudhunga."),
    "not_understood": (
        "I could not match this question to a check I can run, so I will not guess. I can answer from the call, internet, "
        "subscriber and bank records: top contacts, night calls, busiest days, first and last calls, call forwarding, "
        "quick or round transfers, balances, calls close to transfers, one number's profile, the timeline, links with "
        "your other cases, and what to do next. I can also create a case report, a letter or an email draft.",
        "இந்தக் கேள்வியை என்னால் செய்யக்கூடிய ஒரு சரிபார்ப்புடன் பொருத்த முடியவில்லை; எனவே ஊகிக்க மாட்டேன். அழைப்பு, இணைய, சந்தாதாரர், "
        "வங்கிப் பதிவுகளிலிருந்து பதிலளிக்க முடியும்: அதிகம் பேசிய எண்கள், இரவு அழைப்புகள், அதிக அழைப்பு நாட்கள், முதல் மற்றும் கடைசி "
        "அழைப்பு, call forward, வேகமான அல்லது முழுத்தொகைப் பரிமாற்றங்கள், இருப்பு, பரிமாற்றத்திற்கு அருகிலான அழைப்புகள், ஒரு எண்ணின் விவரம், "
        "காலவரிசை, மற்ற வழக்குகளுடன் தொடர்பு, அடுத்த நடவடிக்கை. வழக்கு அறிக்கை, கடிதம், மின்னஞ்சல் வரைவு ஆகியவற்றையும் உருவாக்க முடியும்.",
        "Indha kelvi ku enna check pannanum nu puriyala, adhanala guess panna maaten. Call, internet, subscriber, bank records la "
        "irundhu solla mudiyum: top contacts, night calls, busiest days, first and last calls, call forwarding, quick illa round "
        "transfers, balance, transfer pakkathula vandha calls, oru number oda profile, timeline, vera cases kooda link, adutha step. Case report, letter, email draft um create panna mudiyum."),

    # --- What next?
    "next_steps": ("Suggested next steps, from gaps in the records:", "பதிவுகளில் உள்ள இடைவெளிகளின் அடிப்படையில் அடுத்த நடவடிக்கைகள்:",
                   "Records la irukkura gaps vachu adutha steps:"),
    "no_gaps": ("No gaps were found by the fixed checks.", "நிர்ணயிக்கப்பட்ட சரிபார்ப்புகளில் இடைவெளி எதுவும் இல்லை.", "Fixed checks la gaps edhuvum illa."),
    "gap_STATEMENT_ENDS_EARLY": (
        "Get the statement of account {account} from {ends} onwards. The statement held ends on {ends}, but ₹{amount} was paid into it "
        "from {paid_on} (case {paid_in}).",
        "{account} கணக்கின் {ends}-க்குப் பிந்தைய அறிக்கையைப் பெறவும். உள்ள அறிக்கை {ends} அன்று முடிகிறது; ஆனால் {paid_on} முதல் ₹{amount} "
        "செலுத்தப்பட்டுள்ளது (வழக்கு {paid_in}).",
        "{account} account oda {ends} ku apram statement vaangunga. Irukkura statement {ends} la mudiyudhu, aana {paid_on} la irundhu "
        "₹{amount} andha account ku poirukku (case {paid_in})."),
    "gap_NO_STATEMENT": (
        "Get the statement and KYC of account {account}. It received ₹{amount} (payments: {count}), and no statement is held.",
        "{account} கணக்கின் அறிக்கை மற்றும் KYC விவரங்களைப் பெறவும். {count} பரிவர்த்தனைகளில் ₹{amount} பெற்றுள்ளது; அறிக்கை இல்லை.",
        "{account} account oda statement um KYC um vaangunga. {count} payments la ₹{amount} vandhirukku, statement illa."),
    "gap_UPI_ACCOUNT_UNKNOWN": (
        "Ask the bank or UPI provider which account is behind {account}. It received ₹{amount} (payments: {count}).",
        "{account} UPI ID-யின் வங்கிக் கணக்கு எது என வங்கி அல்லது UPI நிறுவனத்திடம் கேட்கவும். {count} பரிவர்த்தனைகளில் ₹{amount} பெற்றுள்ளது.",
        "{account} UPI pinnaadi endha account nu bank illa UPI provider kitta kelunga. {count} payments la ₹{amount} vandhirukku."),
    "gap_NO_CDR": ("Get the CDR of {phone}. It is linked to money or forwarded calls, but its own CDR is not held.",
                   "{phone} எண்ணின் CDR பெறவும். பணம் அல்லது call forward-உடன் தொடர்புள்ளது; ஆனால் அதன் CDR இல்லை.",
                   "{phone} oda CDR vaangunga. Panam illa call forward kooda link irukku, aana adhoda CDR illa."),
    "gap_NO_CAF": ("Get the CAF (subscriber details) of {phone}.", "{phone} எண்ணின் CAF (சந்தாதாரர் விவரம்) பெறவும்.", "{phone} oda CAF (subscriber details) vaangunga."),
    "gap_IP_SUBSCRIBER": (
        "Ask the operator who used the public IP and port of {count} internet sessions that were open during transfers. Give the exact time.",
        "பரிமாற்ற நேரத்தில் இருந்த {count} இணைய அமர்வுகளின் public IP மற்றும் port-ஐப் பயன்படுத்தியவர் யார் என, சரியான நேரத்துடன் நிறுவனத்திடம் கேட்கவும்.",
        "Transfer time la irundha {count} internet sessions oda public IP um port um yaar use pannaanga nu exact time kuduthu operator kitta kelunga."),
    "gap_NO_CLOCK_TIMES": (
        "Ask the bank for transaction times of account {account}. {count} rows show only the date, so they cannot be matched with calls.",
        "{account} கணக்கின் பரிவர்த்தனை நேரங்களை வங்கியிடம் கேட்கவும். {count} வரிசைகளில் தேதி மட்டுமே உள்ளது; அழைப்புகளுடன் பொருத்த முடியாது.",
        "{account} account transaction time bank kitta kelunga. {count} rows la date mattum dhaan irukku, calls kooda match panna mudiyaadhu."),
    "gap_LINKS_NOT_CONFIRMED": ("Confirm or reject {count} suggested phone-account links.", "பரிந்துரைக்கப்பட்ட {count} எண்-கணக்கு இணைப்புகளை உறுதி செய்யவும் அல்லது நிராகரிக்கவும்.",
                                "{count} suggested phone-account links ah confirm illa reject pannunga."),
    "gap_FILES_NOT_READ": ("Check {count} files that were not read: {files}.", "படிக்கப்படாத {count} கோப்புகளைப் பார்க்கவும்: {files}.",
                           "Read aagaadha {count} files ah paarunga: {files}."),
    "gap_ROWS_REJECTED": ("Check {count} unreadable rows in the original files.", "படிக்க முடியாத {count} வரிசைகளை அசல் கோப்புகளில் பார்க்கவும்.",
                          "Read panna mudiyaadha {count} rows ah original files la paarunga."),

    # --- Documents
    "doc_made": ("Created: {title}, version {version}.", "உருவாக்கப்பட்டது: {title}, பதிப்பு {version}.", "Create aayiduchu: {title}, version {version}."),
    "doc_about": ("It is about {about}, for the period {start} to {end}.", "இது {about} பற்றியது; காலம்: {start} முதல் {end} வரை.",
                  "Idhu {about} pathi, {start} la irundhu {end} varai."),
    "doc_check": ("Read it before you sign and send it.", "கையொப்பமிட்டு அனுப்பும் முன் சரிபார்க்கவும்.", "Sign panni anuppuradhukku munnadi check pannunga."),
    "doc_check_email": (
        "This is only a draft. Nothing was sent. Check it, then send it from your official email.",
        "இது வரைவு மட்டுமே; எதுவும் அனுப்பப்படவில்லை. சரிபார்த்து, உங்கள் அலுவலக மின்னஞ்சலில் இருந்து அனுப்பவும்.",
        "Idhu draft mattum dhaan, edhuvum anuppala. Check pannitu unga official email la irundhu anuppunga."),
    "doc_law": (
        "No section of law was added. To print one, fill in \"Section of law\" in the document form after checking with the Legal Cell.",
        "சட்டப் பிரிவு எதுவும் சேர்க்கப்படவில்லை. சேர்க்க, Legal Cell-இடம் சரிபார்த்த பின் ஆவணப் படிவத்தில் \"சட்டப் பிரிவு\" பகுதியை நிரப்பவும்.",
        "Law section edhuvum serkala. Serkanumna, Legal Cell kitta check pannitu document form la \"Section of law\" fill pannunga."),
    "doc_missing": ("I need these details first. Nothing was created.", "முதலில் இந்த விவரங்கள் தேவை. எதுவும் உருவாக்கப்படவில்லை.",
                    "Mudhalla indha details venum. Edhuvum create aagala."),
    "doc_form": ("Fill them in on the document form.", "ஆவணப் படிவத்தில் இவற்றை நிரப்பவும்.", "Document form la idha fill pannunga."),
    "doc_recipient": (
        "Who is it for: a telecom operator or a bank? Please ask for one letter at a time.",
        "யாருக்கு: தொலைத்தொடர்பு நிறுவனத்திற்கா, வங்கிக்கா? ஒரு நேரத்தில் ஒரு கடிதம் கேட்கவும்.",
        "Yaarukku: telecom operator ku ah, bank ku ah? Oru nerathula oru letter kelunga."),
    "doc_failed": ("The document was not created. {reason}", "ஆவணம் உருவாக்கப்படவில்லை. {reason}", "Document create aagala. {reason}"),
    "doc_PHONE_NOT_IN_RECORDS": ("Check: {value} does not appear in this case's CDR or CAF.", "சரிபார்க்கவும்: {value} இந்த வழக்கின் CDR அல்லது CAF-இல் இல்லை.",
                                 "Check pannunga: {value} indha case CDR illa CAF la illa."),
    "doc_OPERATOR_DIFFERS_FROM_CAF": ("Check the operator. The CAF says {value}.", "நிறுவனத்தைச் சரிபார்க்கவும். CAF-இல் உள்ளது: {value}.",
                                      "Operator check pannunga. CAF la irukkuradhu: {value}."),
    "doc_ACCOUNT_NOT_IN_RECORDS": ("Check: account {value} does not appear in this case's records.", "சரிபார்க்கவும்: {value} கணக்கு இந்த வழக்கின் பதிவுகளில் இல்லை.",
                                   "Check pannunga: {value} account indha case records la illa."),
    "doc_BANK_DIFFERS_FROM_STATEMENT": ("Check the bank. The statement says {value}.", "வங்கியைச் சரிபார்க்கவும். கணக்கு அறிக்கையில் உள்ளது: {value}.",
                                        "Bank check pannunga. Statement la irukkuradhu: {value}."),
    "doc_PDF_NOT_AVAILABLE": ("Only DOCX was made. {value}", "DOCX மட்டுமே உருவாக்கப்பட்டது. {value}", "DOCX mattum create aachu. {value}"),

    # --- Law, only when asked
    "legal_stamp": ("ADVISORY ONLY – subject to Legal Cell verification.", "ஆலோசனை மட்டுமே – சட்டப் பிரிவின் (Legal Cell) சரிபார்ப்புக்கு உட்பட்டது.",
                    "ADVISORY mattum dhaan – Legal Cell verify pannanum."),
    "legal_intro": (
        "Provisions to consider for this kind of case. Whether each one applies depends on facts these records do not prove.",
        "இத்தகைய வழக்கில் பரிசீலிக்கக்கூடிய பிரிவுகள். ஒவ்வொன்றும் பொருந்துமா என்பது இந்தப் பதிவுகள் நிரூபிக்காத உண்மைகளைப் பொறுத்தது.",
        "Indha maadhiri case la consider panna vendiya sections. Ovvonnum porundhuma nu indha records prove pannadha facts poruthu."),
    "legal_new": (
        "Incident date {date} is on or after 01-07-2024, so BNS, BNSS and BSA are listed.",
        "சம்பவ தேதி {date}, 01-07-2024 அன்றோ அதற்குப் பிறகோ; எனவே BNS, BNSS, BSA பட்டியலிடப்பட்டுள்ளன.",
        "Incident date {date}, 01-07-2024 ku apram, adhanala BNS, BNSS, BSA list pannirukku."),
    "legal_old": (
        "Incident date {date} is before 01-07-2024, so IPC is listed for offences. CrPC or BNSS, and the Evidence Act or BSA, depend on when each step is taken.",
        "சம்பவ தேதி {date}, 01-07-2024-க்கு முன்; எனவே குற்றங்களுக்கு IPC பட்டியலிடப்பட்டுள்ளது. CrPC/BNSS, Evidence Act/BSA எது என்பது நடவடிக்கை எடுக்கும் தேதியைப் பொறுத்தது.",
        "Incident date {date}, 01-07-2024 ku munnadi, adhanala offences ku IPC list pannirukku. CrPC illa BNSS, Evidence Act illa BSA nu step edukkura naal poruthu."),
    "legal_item": ("• {law}: {about}", "• {law}: {about}", "• {law}: {about}"),
    "legal_records": ("Records in this case to show the Legal Cell:", "Legal Cell-இடம் காட்ட வேண்டிய இந்த வழக்கின் பதிவுகள்:",
                      "Legal Cell kitta kaatta vendiya indha case records:"),
}


def say(key: str, language: ChatLanguage, **values: Any) -> str:
    return TEXT[key][COLUMN[language]].format(**values)


# --- Values ------------------------------------------------------------------
def rupees(amount: str) -> str:
    """'150000.00' -> '1,50,000.00' (Indian grouping)."""
    whole, _, paise = f"{Decimal(amount):.2f}".partition(".")
    sign, whole = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}{','.join([*groups, tail])}.{paise}"


def day(iso: str) -> str:
    return f"{iso[8:10]}-{iso[5:7]}-{iso[:4]}"


def moment(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d-%m-%Y %H:%M:%S")


def clock(hour: int) -> str:
    return f"{hour:02d}:00"
