# Categories: Hebrew label -> English CLIP prompts (CLIP works best in English)
# Tagging is a suggestion for review, never a certainty. Especially
# "צנוע / לא צנוע" is subjective and must be checked by the user.
CATEGORIES = {
    "אני+בחורה": [
        "a man and a woman together smiling at the camera",
        "a couple selfie of a man and a woman",
    ],
    "אישה+ים": [
        "a woman at the beach by the sea",
        "a woman standing in the ocean water",
    ],
    "צנוע": [
        "a person wearing modest clothing covering arms and legs",
        "people in conservative modest dress",
    ],
    "לא צנוע": [
        "a person in swimwear at the beach",
        "a person wearing revealing summer clothing",
    ],
    "אני לבד": [
        "a selfie of one man alone",
        "a portrait of a single man",
    ],
    "חברים": [
        "a group of friends together laughing",
        "friends at a party table",
    ],
    "אפייה": [
        "baking a cake in a kitchen",
        "a decorated cake on a table",
        "hands kneading dough with flour",
    ],
    "פסטיבל": [
        "a music festival crowd with stage lights",
        "people dancing at an outdoor festival at night",
    ],
    "מסמכים": [
        "a scanned document with printed text",
        "a photo of an official paper document",
    ],
    "צילומי מסך": [
        "a smartphone screenshot of an app",
        "a screenshot of a chat conversation",
    ],
    "מטושטשות": [],  # detected by blur score, not CLIP
    # Detected from path/size (SDK icons, .codex skills, project assets,
    # dev screenshots...), not CLIP. Hidden from the personal gallery
    # by default; handled last, never auto-deleted.
    "תמונות תוכנה/פרויקטים": [],
    "ים/חוף": [
        "the sea and beach with waves",
    ],
    "אוכל": [
        "a plate of food on a table",
    ],
    "ילדים": [
        "children playing together",
    ],
    "טבע/נוף": [
        "a landscape of nature mountains and sky",
    ],
    "בחורה בלונדינית": [
        "a blonde woman", "a woman with blonde hair smiling",
    ],
    "בחורה שחורת שיער": [
        "a woman with black hair",
    ],
    "אישה בשמלה": [
        "a woman wearing a dress",
    ],
    "בגד ים": [
        "a woman in a bikini swimsuit",
    ],
    "זוג": [
        "a romantic couple together",
    ],
    "סלפי": [
        "a close-up selfie portrait",
    ],
    "חתונה": [
        "a wedding celebration bride and groom",
    ],
    # Engine tags (1.9.0, local models): body/animals/objects/OCR/
    # quality. No CLIP prompts - the engines produce these tags.
    "חיות": [], "כלב": [], "חתול": [], "גוף מלא": [], "גוף": [],
    "כמה אנשים": [], "אדם": [], "טקסט בתמונה": [], "חדה": [],
    "חשוכה": [], "איכות גבוהה": [], "רכב": [], "טלפון": [],
    "מסיבה/מועדון": [
        "people partying in a nightclub with colored lights",
    ],
}

# Filename / path hints used when no local model is installed.
PATH_HINTS = {
    "צילומי מסך": ["screenshot", "screenshots", "screen_", "צילום מסך"],
    "מסמכים": ["scan", "document", "doc_", "מסמך", "חשבונית", "invoice", "receipt"],
    "אפייה": ["cake", "baking", "עוגה", "אפייה", "אפיה"],
    "פסטיבל": ["festival", "פסטיבל", "concert"],
    "ים/חוף": ["beach", "sea", "חוף", "ים"],
    "אישה+ים": ["beach", "חוף"],
}
