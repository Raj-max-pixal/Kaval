"""A fixed list of provisions, shown only when the officer asks for law.

Have the Legal Cell review this file before real use. The language model never
sees it and cannot add to it.
"""

from datetime import date

NEW_LAWS_FROM = date(2024, 7, 1)     # BNS, BNSS and BSA replaced IPC, CrPC and the Evidence Act

# (law from 1 July 2024, law before or None, (English, Tamil, Tanglish))
PROVISIONS: list[tuple[str, str | None, tuple[str, str, str]]] = [
    ("BNS s.318(4)", "IPC s.420", (
        "cheating and dishonestly inducing delivery of property", "ஏமாற்றி, நேர்மையற்ற முறையில் சொத்தைக் கொடுக்கத் தூண்டுதல்",
        "emaathi, panam illa property kudukka vaikkuradhu")),
    ("BNS s.319(2)", "IPC s.419", (
        "cheating by personation", "ஆள்மாறாட்டம் செய்து ஏமாற்றுதல்", "aal maaraattam panni emaathuradhu")),
    # No IPC match: s.410 did not count property obtained by cheating as stolen property.
    ("BNS s.317(2)", None, (
        "receiving stolen property, which now includes property obtained by cheating; consider for account holders who received the money",
        "திருட்டுச் சொத்தைப் பெறுதல் (ஏமாற்றிப் பெற்ற சொத்தும் இதில் அடங்கும்); பணம் பெற்ற கணக்குதாரர்களுக்குப் பரிசீலிக்கவும்",
        "thiruttu sothu vaanguradhu (emaathi vaangina sothum idhula varum); panam vaangina account holders ku consider pannunga")),
    ("BNS s.61(2)", "IPC s.120B", ("criminal conspiracy", "குற்றச் சதி", "kutra sadhi (conspiracy)")),
    ("BNS s.3(5)", "IPC s.34", ("common intention of several persons", "பலரின் பொது நோக்கம்", "pala per oda common intention")),
    ("IT Act s.66C", "IT Act s.66C", (
        "identity theft (password, electronic signature or other unique identification)",
        "அடையாளத் திருட்டு (கடவுச்சொல், மின்னணுக் கையொப்பம் அல்லது பிற தனித்த அடையாளம்)",
        "identity thiruttu (password, e-signature, vera unique ID)")),
    ("IT Act s.66D", "IT Act s.66D", (
        "cheating by personation using a communication device or computer resource",
        "தொடர்புச் சாதனம் அல்லது கணினி மூலம் ஆள்மாறாட்டம் செய்து ஏமாற்றுதல்",
        "phone illa computer vachu aal maaraattam panni emaathuradhu")),
    ("PMLA s.3 and s.4", "PMLA s.3 and s.4", (
        "money laundering; investigated by the ED and only with a scheduled offence, so ask the Legal Cell about a reference",
        "பணமோசடி (money laundering); பட்டியலிடப்பட்ட குற்றம் இருந்தால் மட்டுமே, விசாரணை ED செய்யும்; பரிந்துரை குறித்து Legal Cell-இடம் கேட்கவும்",
        "money laundering; scheduled offence irundha mattum, ED dhaan investigate pannum, reference pathi Legal Cell kitta kelunga")),
    ("Telecommunications Act 2023 s.42(3)", "Telecommunications Act 2023 s.42(3) (in force from 26-06-2024)", (
        "SIM or telecom identifier obtained by fraud, cheating or personation",
        "மோசடி அல்லது ஆள்மாறாட்டம் மூலம் SIM அல்லது தொலைத்தொடர்பு அடையாளம் பெறுதல்",
        "fraud illa aal maaraattam panni SIM vaanguradhu")),
    ("TRAI TCCCPR 2018", "TRAI TCCCPR 2018", (
        "rules on unsolicited commercial calls and messages; consider only if spam calls or SMS were used",
        "கோரப்படாத வணிக அழைப்பு மற்றும் செய்தி விதிகள்; spam அழைப்பு அல்லது SMS பயன்படுத்தப்பட்டிருந்தால் மட்டும்",
        "ketkaadha commercial calls, SMS rules; spam calls illa SMS use aagirundha mattum")),
    ("BNSS s.94", "CrPC s.91 / BNSS s.94", (
        "written order to produce documents or electronic records (bank statement, CDR, CAF, IPDR)",
        "ஆவணம் அல்லது மின்னணுப் பதிவுகளை (வங்கி அறிக்கை, CDR, CAF, IPDR) சமர்ப்பிக்க எழுத்துப்பூர்வ உத்தரவு",
        "documents illa electronic records (bank statement, CDR, CAF, IPDR) kudukka written order")),
    ("BNSS s.106 and s.107", "CrPC s.102 / BNSS s.106 and s.107", (
        "seizure of property, and attachment of proceeds of crime through the court; High Courts differ on which one allows an account "
        "freeze, so confirm first",
        "சொத்தைக் கைப்பற்றுதல், குற்றத்தின் வருவாயை நீதிமன்றம் மூலம் இணைத்தல்; கணக்கை முடக்க எது பொருந்தும் என்பதில் உயர் நீதிமன்றங்கள் "
        "வேறுபடுகின்றன; முதலில் உறுதி செய்யவும்",
        "property seize pannuradhu, crime panam court moolama attach pannuradhu; account freeze ku edhu nu High Courts vera vera "
        "solludhu, mudhalla confirm pannunga")),
    ("BSA s.63(4)", "Evidence Act s.65B(4) / BSA s.63(4)", (
        "certificate for electronic records, with hash value", "மின்னணுப் பதிவுகளுக்கான சான்றிதழ், hash மதிப்புடன்",
        "electronic records ku certificate, hash value oda")),
]


def provisions(incident: date, column: int) -> list[tuple[str, str]]:
    return [(law, about[column]) for new, old, about in PROVISIONS
            if (law := new if incident >= NEW_LAWS_FROM else old)]
