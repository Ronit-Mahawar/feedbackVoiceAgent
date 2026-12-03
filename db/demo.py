"""Build a demo database so the dashboard can be shown without API keys (decision.md D29).

Writes to data/demo.db (never the real data/feedback.db). Every feedback row is
tagged model='demo' and the dashboard shows a "demo data" banner when it sees one.
Quotes are verbatim substrings of the demo transcripts, like real extractions must be.

    uv run python -m db.demo
    FEEDBACK_DB=data/demo.db uv run python -m web
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

from db.database import (ROOT, connect, save_escalations, save_feedback, seed_customers,
                         set_extraction_status, upsert_call)

DEMO_DB = ROOT / "data" / "demo.db"

CUSTOMERS = [
    {"id": "d01", "name": "Priya Sharma", "product": "Acme PowerBlend 600 blender"},
    {"id": "d02", "name": "Rahul Verma", "product": "Acme AirPure 300 air purifier"},
    {"id": "d03", "name": "Anjali Iyer", "product": "Acme SteamPro iron"},
    {"id": "d04", "name": "Arjun Mehta", "product": "Acme PowerBlend 600 blender"},
    {"id": "d05", "name": "Sneha Kulkarni", "product": "Acme AirPure 300 air purifier"},
    {"id": "d06", "name": "Imran Khan", "product": "Acme ChillMax 1.5T air conditioner"},
    {"id": "d07", "name": "Kavya Reddy", "product": "Acme SteamPro iron"},
    {"id": "d08", "name": "Rohan Das", "product": "Acme PowerBlend 600 blender"},
    {"id": "d09", "name": "Meera Nair", "product": "Acme ChillMax 1.5T air conditioner"},
    {"id": "d10", "name": "Aditya Joshi", "product": "Acme AirPure 300 air purifier"},
    {"id": "d11", "name": "Fatima Shaikh", "product": "Acme SteamPro iron"},
    {"id": "d12", "name": "Vikas Gupta", "product": "Acme PowerBlend 600 blender"},
]


def T(topic, sentiment, summary, quote=None):
    return {"topic": topic, "sentiment": sentiment, "summary": summary, "quote": quote}


def I(description, category, severity, resolved=False):
    return {"description": description, "category": category, "severity": severity, "resolved": resolved}


def FB(depth, sentiment, summary, topics, issues=(), suggestions=(), rating=None, recommend="not_asked",
       langs=("english",), follow_up=None):
    return {"feedback_depth": depth, "overall_sentiment": sentiment, "overall_rating": rating,
            "would_recommend": recommend, "languages_used": list(langs), "summary": summary,
            "topics": list(topics), "issues": list(issues), "suggestions": list(suggestions),
            "follow_up_needed": follow_up is not None, "follow_up_reason": follow_up}


A, C, S = "agent", "customer", "system"

CALLS = [
    dict(cust="d01", days=1, channel="webrtc", dur=142, outcome="completed", turns=[
        (A, "Hi, is this Priya? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your PowerBlend 600 blender. Do you have two minutes?"),
        (C, "haan haan bolo, do minute hai"),
        (A, "Great, thank you! Toh blender kaisa chal raha hai ab tak?"),
        (C, "blender accha hai, smoothie ekdum smooth banti hai but motor bahut noise karti hai, subah sab uth jaate hain"),
        (A, "Arre, subah subah sab uth jaate hain, that's annoying! Noise shuru se hi hai?"),
        (C, "shuru se hi hai. aur delivery bhi teen din late aayi thi"),
        (A, "Sorry about the delay. Kisi friend ko recommend karogi?"),
        (C, "noise ki wajah se pakka nahi bolungi, shayad. agar quieter model ho toh zaroor"),
        (S, "[tool] end_call: reason=completed"),
        (A, "Thank you so much Priya, motor noise wali baat main team ko zaroor bataungi. Take care!")],
     fb=FB("full", "mixed", "Blends well, but the motor is loud enough to wake the household, and delivery was 3 days late. Would recommend a quieter model.",
           [T("product_quality", "positive", "Smoothies come out very smooth.", "smoothie ekdum smooth banti hai"),
            T("product_usability", "negative", "Motor noise wakes the family in the morning.", "motor bahut noise karti hai"),
            T("delivery", "negative", "Delivery was three days late.", "delivery bhi teen din late aayi thi")],
           [I("Blender motor is very loud from day one", "product_defect", "medium"),
            I("Delivered three days after the promised date", "delivery", "low")],
           ["Offer a quieter model"], recommend="maybe", langs=("hinglish",))),
    dict(cust="d02", days=1, channel="webrtc", dur=21, outcome="customer_busy", callback="tomorrow after 6", turns=[
        (A, "Hi, is this Rahul? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your AirPure 300 air purifier. Do you have two minutes?"),
        (C, "I'm driving, call me tomorrow after 6"),
        (S, "[tool] schedule_callback: when=tomorrow after 6"),
        (A, "No problem Rahul, I'll call tomorrow after six. Drive safe!")], fb=None),
    dict(cust="d03", days=2, channel="text", dur=95, outcome="completed",
         escalations=[{"ticket": "ESC-4217", "issue": "SteamPro iron leaks water from the base; ticket from 15 Nov has had no reply", "severity": "normal"}],
         turns=[
        (A, "Hi, is this Anjali? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your SteamPro iron. Do you have two minutes?"),
        (C, "Yes. Honestly I'm annoyed. The iron is STILL leaking water and nobody replied to my complaint."),
        (A, "I'm really sorry, Anjali, that's frustrating. Let me raise this with our support team right now."),
        (S, "[tool] escalate_to_human: issue=SteamPro iron leaks water from the base, severity=normal"),
        (A, "Done, your ticket number is four two one seven. Apart from the leak, how's the ironing itself?"),
        (C, "When it works it heats up fast, I'd say 4 out of 10 overall because of the leak."),
        (A, "Thanks Anjali, the support team will call you soon. Bye!")],
     fb=FB("partial", "negative", "Iron still leaks water and her earlier complaint got no reply. Heats up fast when it works; rates it 4/10.",
           [T("product_quality", "negative", "Iron leaks water from the base.", "The iron is STILL leaking water"),
            T("support_experience", "negative", "No reply to her earlier complaint.", "nobody replied to my complaint"),
            T("product_usability", "positive", "Heats up fast.", "it heats up fast")],
           [I("Iron leaks water from the base", "product_defect", "high"),
            I("Complaint from 15 Nov never answered", "support", "medium")],
           rating=4, follow_up="Escalated: leaking iron and unanswered ticket")),
    dict(cust="d04", days=3, channel="webrtc", dur=168, outcome="completed", turns=[
        (A, "Hi, is this Arjun? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your PowerBlend 600 blender. Do you have two minutes?"),
        (C, "Sure, go ahead."),
        (A, "Thanks! How has the blender been so far?"),
        (C, "Honestly it's great. I make protein shakes every morning and it crushes ice really well."),
        (A, "Ice crushing every morning, nice! Anything that's bugged you?"),
        (C, "The lid is a bit hard to clean, stuff gets stuck in the rubber seal."),
        (A, "Ah, the seal, got it. Would you recommend it to a friend?"),
        (C, "Yes, already did actually, my brother bought one. I'd give it a nine."),
        (A, "That's lovely to hear, thanks Arjun! I'll pass on the lid cleaning point. Have a great day!")],
     fb=FB("full", "positive", "Very happy: daily protein shakes, crushes ice well; already referred his brother. Lid seal is hard to clean.",
           [T("product_quality", "positive", "Crushes ice really well.", "it crushes ice really well"),
            T("product_usability", "negative", "Food gets stuck in the lid's rubber seal.", "stuff gets stuck in the rubber seal")],
           [I("Lid rubber seal traps food and is hard to clean", "usability", "low")],
           ["Make the lid seal removable or easier to clean"], rating=9, recommend="yes")),
    dict(cust="d05", days=3, channel="webrtc", dur=131, outcome="completed", turns=[
        (A, "Hi, is this Sneha? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your AirPure 300 air purifier. Do you have two minutes?"),
        (C, "haan ji, boliye"),
        (A, "Thank you! Purifier kaisa lag raha hai?"),
        (C, "bahut accha hai, Pune mein pollution bahut hai aur ab ghar mein saans lena easy lagta hai"),
        (A, "Wah, that's great to hear. Packaging aur delivery theek thi?"),
        (C, "delivery time pe thi, packaging bhi solid thi"),
        (A, "Perfect. Kisi ko recommend karengi?"),
        (C, "haan bilkul, bas filter thoda mehenga hai"),
        (A, "Samajh gayi, filter price wali baat note kar li. Thank you Sneha, take care!")],
     fb=FB("full", "positive", "Breathing feels easier at home given Pune's pollution; on-time delivery and solid packaging. Finds replacement filters expensive.",
           [T("product_overall", "positive", "Breathing at home is easier.", "ab ghar mein saans lena easy lagta hai"),
            T("delivery", "positive", "Delivered on time.", "delivery time pe thi"),
            T("packaging", "positive", "Packaging was solid.", "packaging bhi solid thi"),
            T("value_for_money", "negative", "Replacement filters are expensive.", "filter thoda mehenga hai")],
           suggestions=["Lower the price of replacement filters"], recommend="yes", langs=("hinglish",))),
    dict(cust="d06", days=4, channel="webrtc", dur=187, outcome="completed",
         escalations=[{"ticket": "ESC-5581", "issue": "AC smells of burning plastic when switched on", "severity": "urgent"}],
         turns=[
        (A, "Hi, is this Imran? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your ChillMax 1.5T air conditioner. Do you have two minutes?"),
        (C, "Yes, good that you called. The AC smells like burning plastic for the first few minutes"),
        (A, "That sounds worrying, thank you for telling me. Please don't use it until it's checked. I'm marking this urgent."),
        (S, "[tool] escalate_to_human: issue=AC smells of burning plastic when switched on, severity=urgent"),
        (A, "Your ticket is five five eight one; a technician will contact you today. Is the cooling itself okay?"),
        (C, "Cooling is fine, installation guy was also very professional"),
        (A, "Glad the installation went well. Thanks Imran, the team will be in touch today. Take care!")],
     fb=FB("partial", "negative", "Burning plastic smell when the AC starts: escalated as urgent. Cooling is fine and installation was professional.",
           [T("product_quality", "negative", "Burning plastic smell on start-up.", "The AC smells like burning plastic"),
            T("support_experience", "positive", "Installer was professional.", "installation guy was also very professional")],
           [I("Burning plastic smell during first minutes of operation", "product_defect", "high")],
           follow_up="Urgent safety escalation: burning smell")),
    dict(cust="d07", days=5, channel="webrtc", dur=34, outcome="no_response", turns=[
        (A, "Hi, is this Kavya? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your SteamPro iron. Do you have two minutes?"),
        (S, "[The customer has been silent for a while. Gently check whether they're still there, in one short sentence.]"),
        (A, "Hello, are you still there?"),
        (A, "Looks like I've lost you. I'll try another time. Take care!")], fb=None),
    dict(cust="d08", days=6, channel="text", dur=88, outcome="completed", turns=[
        (A, "Hi, is this Rohan? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your PowerBlend 600 blender. Do you have two minutes?"),
        (C, "ya ok"),
        (A, "Thanks! How's the blender been?"),
        (C, "it's fine"),
        (A, "Glad it's working. Anything you'd change about it?"),
        (C, "not really, it does the job"),
        (A, "Fair enough! Thanks for your time Rohan, have a good one.")],
     fb=FB("partial", "neutral", "Short answers: blender is fine and does the job; no complaints or suggestions.",
           [T("product_overall", "neutral", "Product works fine.", "it does the job")])),
    dict(cust="d09", days=7, channel="webrtc", dur=154, outcome="completed", turns=[
        (A, "Hi, is this Meera? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your ChillMax 1.5T air conditioner. Do you have two minutes?"),
        (C, "yes tell me"),
        (A, "How has the AC been?"),
        (C, "cooling is excellent, room cools in five minutes. but installation took two days after delivery"),
        (A, "Fast cooling but a wait for installation, got it. Was the delay a problem?"),
        (C, "a bit, it was very hot those days. also the remote buttons are confusing"),
        (A, "Thanks, both are useful. Would you recommend it?"),
        (C, "yes, for the cooling definitely"),
        (A, "Thank you Meera! I'll share the installation and remote feedback. Bye!")],
     fb=FB("full", "mixed", "Excellent, fast cooling, but installation came two days after delivery during hot weather, and the remote is confusing.",
           [T("product_quality", "positive", "Room cools in five minutes.", "room cools in five minutes"),
            T("delivery", "negative", "Installation took two days after delivery.", "installation took two days after delivery"),
            T("product_usability", "negative", "Remote buttons are confusing.", "the remote buttons are confusing")],
           [I("Installation scheduled two days after delivery", "delivery", "medium"),
            I("Remote control buttons are confusing", "usability", "low")],
           ["Same-day installation", "Simpler remote layout"], recommend="yes")),
    dict(cust="d10", days=8, channel="webrtc", dur=12, outcome="technical_failure", turns=[], fb=None),
    dict(cust="d11", days=9, channel="webrtc", dur=40, outcome="customer_declined", turns=[
        (A, "Hi, is this Fatima? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your SteamPro iron. Do you have two minutes?"),
        (C, "no thanks, not interested"),
        (A, "No problem at all, sorry to bother you. Have a nice day!")], fb=None),
    dict(cust="d12", days=10, channel="webrtc", dur=120, outcome="completed", turns=[
        (A, "Hi, is this Vikas? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your PowerBlend 600 blender. Do you have two minutes?"),
        (C, "haan bolo"),
        (A, "Blender kaisa chal raha hai?"),
        (C, "mast hai yaar, chutney bahut fine pisti hai. box thoda damaged aaya tha but blender safe tha"),
        (A, "Chutney fine pisti hai, badhiya! Box damage ke liye sorry. Recommend karoge?"),
        (C, "haan, already do logon ko bola hai. ten out of ten"),
        (A, "Wah, thank you Vikas! Packaging wali baat team tak pahuncha dungi. Bye!")],
     fb=FB("full", "positive", "Loves it for chutneys, already told two people; 10/10. Box arrived damaged but the blender was fine.",
           [T("product_quality", "positive", "Grinds chutney very finely.", "chutney bahut fine pisti hai"),
            T("packaging", "negative", "Box arrived damaged; product was safe.", "box thoda damaged aaya tha")],
           [I("Outer box arrived damaged (product unharmed)", "packaging", "low")],
           rating=10, recommend="yes", langs=("hinglish",))),
]


def build(path: Path = DEMO_DB, now: datetime | None = None) -> Path:
    if path.exists():
        path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    with connect(path) as conn:
        fill(conn, now)
    return path


def fill(conn, now: datetime | None = None) -> None:
    """Write the demo customers, calls, feedback and tickets into an empty database (either kind)."""
    now = now or datetime.now().replace(microsecond=0)
    conn.execute("DELETE FROM customers")  # drop auto-seeded real customers; demo uses its own
    seed_customers(conn, [{**c, "phone": f"+9199990000{i:02d}", "consented": True,
                           "order_date": None, "delivered_date": None, "delivery_note": None,
                           "past_tickets": [], "language_hint": None}
                          for i, c in enumerate(CUSTOMERS, 1)])
    for i, c in enumerate(CALLS):
        created = now - timedelta(days=c["days"], hours=i)
        call_id = created.strftime("%Y%m%d-%H%M%S") + "-demo"
        upsert_call(conn, {"id": call_id, "customer_id": c["cust"], "channel": c["channel"],
                           "duration_s": c["dur"], "outcome": c["outcome"],
                           "callback_time": c.get("callback"),
                           "turns": [{"speaker": s, "text": t} for s, t in c["turns"]]})
        conn.execute("UPDATE calls SET created_at = ? WHERE id = ?",
                     (created.strftime("%Y-%m-%d %H:%M:%S"), call_id))
        save_escalations(conn, call_id, c.get("escalations", []))
        if c["fb"]:
            save_feedback(conn, call_id, c["fb"], model="demo", dropped_quotes=0)
            set_extraction_status(conn, call_id, "done")
        else:
            set_extraction_status(conn, call_id, "skipped", "demo: no conversation")


def check_quotes(path: Path = DEMO_DB) -> None:
    """Demo data must obey the same rule as real extraction: quotes are verbatim."""
    from extraction.extract import _squash
    with connect(path) as conn:
        for call_id, turns, topics in conn.execute(
                "SELECT c.id, c.turns, f.topics FROM calls c JOIN feedback f ON f.call_id = c.id"):
            said = _squash(" ".join(t["text"] for t in json.loads(turns) if t["speaker"] == "customer"))
            for t in json.loads(topics):
                assert not t["quote"] or _squash(t["quote"]) in said, (call_id, t["quote"])


if __name__ == "__main__":
    p = build()
    check_quotes(p)
    print(f"Demo DB written: {p.relative_to(ROOT)}  ({len(CALLS)} calls, quotes verified)")
    print("Run the dashboard on it:  FEEDBACK_DB=data/demo.db uv run python -m web")
