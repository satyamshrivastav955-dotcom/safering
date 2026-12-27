"""Everything SafeRing says word for word, in English and Hindi.

Fixed lines are used wherever a decision or a safety message is spoken, so an AI model can never
change what they mean.
"""

import re
from typing import Literal

Language = Literal["en", "hi"]

LINES: dict[Language, dict[str, str]] = {
    "en": {
        # To the caller
        "greeting": "Hello, this is an automated assistant answering for {owner}. "
        "This call is transcribed. Who is calling, and what is it about?",
        "follow_up": "Could you tell me a little more about why you're calling?",
        "clear": "Thank you, that's clear.",
        "anything_else": "Is there anything else I should pass on?",
        "what_now": "I understand. What needs to be done now?",
        "missed": "Sorry, I missed that. Who is calling, and what is it about?",
        "hold": "Please hold while I check.",
        "got_answer": "Thank you. One moment, please.",
        "still_checking": "Thanks for waiting. I'm still checking.",
        "anyone_there": "Hello, are you still there?",
        "no_reply": "I can't hear anyone, so I'm ending this call. Goodbye.",
        "scam_blocked": "This call looks like a scam, so I'm ending it now. Goodbye.",
        "connected": "Thanks for holding. I'm connecting you now.",
        "message_taken": "They can't come to the phone right now. "
        "I'll pass on your message. Goodbye.",
        "declined": "They can't take this call. Goodbye.",
        "ended_by_owner": "This call is ending now. Goodbye.",
        # To the person being asked
        "brief_safe": "Hello {person}, SafeRing here. {who} is on the line{about}. "
        "I noticed no warning signs. Press 1 to take the call, press 2 to end it, "
        "or tell me what to ask them.",
        "brief_suspicious": "Hello {person}, SafeRing here. A suspicious caller wants to reach "
        "{owner}, and I have them on hold. {history}{signs}. Tell me what to ask them. "
        "Or press 2 to end the call, or 1 to speak to them yourself.",
        # The same, for someone who answered on the screen of the family app
        "brief_screen": "Hello {person}. A suspicious caller wants to reach {owner}, and I have "
        "them on hold. {history}{signs}. What should I ask them?",
        "choose_screen": "What should I ask them? You can also end the call or take a message.",
        "press_one_screen": "This caller looks suspicious. If you want to speak to them anyway, "
        "use the button to take the call.",
        "no_answer_yet_screen": "They haven't answered. You can ask something else, or end the call.",
        "asking": "Passing that on now.",
        "choose": "Press 1 to take the call, press 2 to end it, or tell me what to ask them.",
        "answer": 'They said: "{text}"',
        "no_answer_yet": "They haven't answered. You can ask something else, or press 2 to end "
        "the call.",
        "seen_scam": "This number has called before, and I ended that call as a scam. ",
        "seen_before": "This number has called before. ",
        "press_one": "This caller looks suspicious, so I need you to press 1 on the keypad "
        "to take the call.",
        "no_codes": "That sounds like a code or an account number, so I won't pass it on. "
        "What else should I ask them?",
        "now_suspicious": "Careful, this caller now looks suspicious. {signs}.",
        "told_scam": "{signs}. That is a scam sign, so I ended the call. "
        "You don't need to do anything. Goodbye.",
        "told_connected": "Connecting you now.",
        "told_declined": "Done, I ended the call. Goodbye.",
        "told_message": "Okay, I'll take a message. Goodbye.",
        "told_left": "The caller hung up. You don't need to do anything. Goodbye.",
        "told_ended": "This call was ended from the dashboard. Goodbye.",
    },
    "hi": {
        "greeting": "नमस्ते, यह {owner} के लिए फ़ोन उठाने वाला ऑटोमेटेड असिस्टेंट है। "
        "यह बातचीत लिखी जा रही है। कौन बोल रहा है, और किस बारे में?",
        "follow_up": "क्या आप थोड़ा और बता सकते हैं कि फ़ोन किस बारे में है?",
        "clear": "धन्यवाद, मैं समझ गया।",
        "anything_else": "क्या कुछ और बताना है?",
        "what_now": "मैं समझ गया। अब क्या करना होगा?",
        "missed": "माफ़ कीजिए, सुनाई नहीं दिया। कौन बोल रहा है, और किस बारे में?",
        "hold": "कृपया रुकिए, मैं पूछकर बताता हूँ।",
        "got_answer": "धन्यवाद। एक मिनट रुकिए।",
        "still_checking": "रुकने के लिए धन्यवाद। मैं अभी पूछ रहा हूँ।",
        "anyone_there": "हैलो, क्या आप लाइन पर हैं?",
        "no_reply": "मुझे कोई आवाज़ नहीं आ रही, इसलिए मैं कॉल बंद कर रहा हूँ। नमस्ते।",
        "scam_blocked": "यह कॉल धोखाधड़ी लग रही है, इसलिए मैं इसे बंद कर रहा हूँ। नमस्ते।",
        "connected": "रुकने के लिए धन्यवाद। मैं आपको जोड़ रहा हूँ।",
        "message_taken": "वे अभी फ़ोन पर नहीं आ सकते। मैं आपका संदेश दे दूँगा। नमस्ते।",
        "declined": "वे यह कॉल नहीं ले सकते। नमस्ते।",
        "ended_by_owner": "यह कॉल अब बंद हो रही है। नमस्ते।",
        "brief_safe": "नमस्ते {person}, मैं SafeRing हूँ। {who} लाइन पर हैं{about}। "
        "मुझे कोई ख़तरे का संकेत नहीं मिला। बात करने के लिए 1 दबाइए, कॉल बंद करने के लिए 2, "
        "या बताइए कि उनसे क्या पूछूँ।",
        "brief_suspicious": "नमस्ते {person}, मैं SafeRing हूँ। एक संदिग्ध कॉलर {owner} से बात "
        "करना चाहता है, और मैंने उसे होल्ड पर रखा है। {history}{signs}। बताइए कि उससे क्या पूछूँ। "
        "या कॉल बंद करने के लिए 2 दबाइए, या ख़ुद बात करने के लिए 1।",
        "brief_screen": "नमस्ते {person}। एक संदिग्ध कॉलर {owner} से बात करना चाहता है, और मैंने उसे "
        "होल्ड पर रखा है। {history}{signs}। मैं उससे क्या पूछूँ?",
        "choose_screen": "मैं उनसे क्या पूछूँ? आप कॉल बंद भी कर सकते हैं या संदेश ले सकते हैं।",
        "press_one_screen": "यह कॉलर संदिग्ध लग रहा है। फिर भी बात करनी हो तो कॉल लेने वाला बटन दबाइए।",
        "no_answer_yet_screen": "उन्होंने अभी जवाब नहीं दिया। आप कुछ और पूछ सकते हैं, या कॉल बंद कर सकते हैं।",
        "asking": "मैं अभी उनसे बात करता हूँ।",
        "choose": "बात करने के लिए 1 दबाइए, कॉल बंद करने के लिए 2, या बताइए कि क्या पूछूँ।",
        "answer": 'उन्होंने कहा: "{text}"',
        "no_answer_yet": "उन्होंने अभी जवाब नहीं दिया। आप कुछ और पूछ सकते हैं, या कॉल बंद करने के लिए 2 दबाइए।",
        "seen_scam": "इस नंबर से पहले भी कॉल आई थी, और मैंने उसे धोखाधड़ी मानकर बंद किया था। ",
        "seen_before": "इस नंबर से पहले भी कॉल आ चुकी है। ",
        "press_one": "यह कॉलर संदिग्ध लग रहा है, इसलिए बात करने के लिए फ़ोन पर 1 दबाइए।",
        "no_codes": "यह कोई कोड या खाता नंबर लग रहा है, इसलिए मैं इसे आगे नहीं बताऊँगा। उनसे और क्या पूछूँ?",
        "now_suspicious": "सावधान, यह कॉलर अब संदिग्ध लग रहा है। {signs}।",
        "told_scam": "{signs}। यह धोखाधड़ी का संकेत है, इसलिए मैंने कॉल बंद कर दी है। "
        "आपको कुछ करने की ज़रूरत नहीं है। नमस्ते।",
        "told_connected": "मैं आपको जोड़ रहा हूँ।",
        "told_declined": "हो गया, मैंने कॉल बंद कर दी। नमस्ते।",
        "told_message": "ठीक है, मैं संदेश ले लूँगा। नमस्ते।",
        "told_left": "कॉलर ने फ़ोन काट दिया। आपको कुछ करने की ज़रूरत नहीं है। नमस्ते।",
        "told_ended": "यह कॉल डैशबोर्ड से बंद कर दी गई। नमस्ते।",
    },
}

# How a warning sign is described out loud.
SIGNS: dict[Language, dict[str, str]] = {
    "en": {
        "secret_request": "they asked for a code, PIN or card details",
        "remote_access": "they want to see or control a device",
        "payment_link": "they want something paid or filled in through a link",
        "call_forwarding": "they asked for a code to be dialled that can redirect calls",
        "unusual_payment": "they want an unusual payment",
        "money_now": "they asked for money",
        "legal_threat": "they threatened arrest or legal action",
        "crime_link": "they mentioned a crime",
        "authority_claim": "they say they are from a bank or a government office",
        "urgency": "they are pushing for a quick decision",
        "secrecy": "they asked for secrecy",
        "account_threat": "they say an account or connection will stop",
        "too_good": "they offered easy money or a refund",
        "family_emergency": "they say a relative is in trouble",
        "new_number": "they say they are using a new number",
        "evasive": "they won't say who they are or why they are calling",
    },
    "hi": {
        "secret_request": "उन्होंने कोड, पिन या कार्ड की जानकारी माँगी",
        "remote_access": "वे फ़ोन या कंप्यूटर देखना या चलाना चाहते हैं",
        "unusual_payment": "वे अजीब तरीके से पैसे माँग रहे हैं",
        "money_now": "उन्होंने पैसे माँगे",
        "legal_threat": "उन्होंने गिरफ़्तारी या केस की धमकी दी",
        "crime_link": "उन्होंने किसी अपराध की बात की",
        "authority_claim": "वे ख़ुद को बैंक या सरकारी दफ़्तर से बता रहे हैं",
        "urgency": "वे जल्दी फ़ैसला करने का दबाव बना रहे हैं",
        "secrecy": "उन्होंने बात छिपाने को कहा",
        "account_threat": "वे कह रहे हैं कि खाता या कनेक्शन बंद हो जाएगा",
        "too_good": "उन्होंने आसान पैसे या रिफ़ंड का लालच दिया",
        "family_emergency": "वे कह रहे हैं कि कोई रिश्तेदार मुसीबत में है",
        "payment_link": "वे लिंक से पैसे या जानकारी माँग रहे हैं",
        "call_forwarding": "वे ऐसा कोड डायल करने को कह रहे हैं जिससे कॉल किसी और को जा सकती है",
        "new_number": "वे कह रहे हैं कि उनका नंबर नया है",
        "evasive": "वे नहीं बता रहे कि वे कौन हैं या क्यों फ़ोन किया",
    },
}
UNSURE_SIGN: dict[Language, str] = {
    "en": "something they said doesn't add up",
    "hi": "उनकी कोई बात ठीक नहीं लग रही",
}
SOMEONE: dict[Language, str] = {"en": "The caller", "hi": "कॉलर"}
ABOUT: dict[Language, str] = {"en": ', about: "{purpose}"', "hi": ', विषय: "{purpose}"'}

# Said when a reply is slow to start, so the caller never hears dead air.
ACKS: dict[Language, tuple[str, ...]] = {
    "en": ("Okay.", "I see.", "Alright."),
    "hi": ("जी।", "अच्छा।", "ठीक है।"),
}

_DEVANAGARI = re.compile(r"[\u0900-\u097f]")
_HINGLISH = re.compile(
    r"\b(?:main|mera|mere|meri|mujhe|aap|aapka|aapke|aapki|aapko|hai|hain|hoon|raha|rahi|rahe|"
    r"kya|kyun|nahi|nahin|bol|baat|karna|karo|kar|kijiye|dijiye|bataiye|bata|haan|ji|namaste|"
    r"woh|yeh|liye|wala|abhi|kal|thi|tha|toh|mein|gaya|jayega)\b",
    re.IGNORECASE,
)


def detect_language(text: str) -> Language | None:
    """Tell English from Hindi or Hinglish. None means the text is too short to say."""
    if _DEVANAGARI.search(text) or len(_HINGLISH.findall(text)) >= 2:
        return "hi"
    return "en" if len(text.split()) >= 3 else None


def line(key: str, language: Language, **values: str) -> str:
    return LINES[language][key].format(**values)


def describe_signs(signal_ids: list[str], language: Language, most: int = 3) -> str:
    said = [SIGNS[language][signal_id] for signal_id in signal_ids[:most]]
    text = said[-1] if said else UNSURE_SIGN[language]
    if len(said) > 1:
        # Each sign is a sentence of its own, so the last one needs a comma too.
        text = f"{', '.join(said[:-1])}{', and' if language == 'en' else ' और'} {text}"
    return text[0].upper() + text[1:]
