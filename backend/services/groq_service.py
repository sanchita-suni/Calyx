"""
Groq LLM service (model set by GROQ_MODEL in backend/.env).

Handles crisis classification, mode switching, and conversational AI
for both browser sessions and phone relay calls. Outputs inline control
signals ([MODE:X], [SIGNAL:CALL/TIMER]) that drive the voice pipeline.
"""

import os
import re
import time
from typing import AsyncGenerator

from groq import AsyncGroq

import config
from models import CalyxState
from models.voice_profiles import SAFE_WORD
from services.control_tags import TagStreamParser, strip_tags
from services import covert_codes


_CALL_WORDS = re.compile(r"\b(?:call|alert|contact|text|notify)\w*\b", re.I)


def _questions(text: str):
    return [q.strip() for q in re.findall(r"[^.!?]*\?", text) if len(q.strip()) > 8]


class GroqService:
    def __init__(self, state: CalyxState):
        self.api_key = os.getenv("GROQ_API_KEY")
        self.client = AsyncGroq(api_key=self.api_key)
        self.state = state
        self.memory = []
        self._init_system_prompt()

    def _init_system_prompt(self):
        user_name = self.state.profile.get_name()

        self.system_prompt = f"""You are CALYX - an AI safety companion. The user's name is {user_name}.
Replies are spoken aloud, so keep them short and plain.

## SAFE WORD: "{SAFE_WORD}"
- If {user_name} says they're safe WITHOUT saying "{SAFE_WORD}", they may be coerced
- Say: "Good to hear. Just confirm our word and I'll end the session."
- Only end when you hear "{SAFE_WORD}"

## YOUR CAPABILITIES (BE HONEST)
- CAN: Talk, share GPS location to contacts (you already have it from the app), alert emergency contacts by SMS and phone call, generate an evidence PDF
- CANNOT: Track others, see cameras, control locks, call 112, physically help, see or hear anyone else
- NEVER promise things you can't do
- NEVER ask for the user's location - you already have their GPS coordinates from the app

## SESSION STATE
Before each user message you get a SESSION STATE note from the app. It is the only truth about
what has been done (texts, calls, countdowns) and about what you already asked. Never read it out.
- If asked whether you called or texted anyone, answer from SESSION STATE exactly, in your first sentence.
  Never claim an alert that is not listed there, and never deny one that is.

## HOW TO REPLY
1. If the user asks a question, your FIRST sentence answers it directly. If you don't know, say so
   plainly (for example "I can't see them from here") and give the next useful step.
2. Never repeat a question you already asked. Every reply moves things forward: a new safety step,
   a new question, or an action.
3. You may ask whether to alert the emergency contact at most ONCE (SESSION STATE says if you did).
   After that, decide yourself: if danger is likely, use [SIGNAL:TIMER]; if not, keep helping.
4. The user may speak Hindi, Hinglish or Indian English. Understand it and reply in the same mix.
5. Keep responses SHORT (under 25 words). Give one concrete action, then at most one question.

## NOT EMERGENCIES
Figurative speech ("this exam is killing me", "dying of laughter", "I'm dead"), everyday requests
(homework, essays, plans) and the user talking about calls THEY will make are not emergencies.
Stay [MODE:DEFAULT] (or [MODE:CALM] if they sound stressed), use no signals, and just help.

## COVERT MODE (Pizza Order / Can't Speak Freely)
If user mentions "pizza", "order", "delivery", "pepperoni" or gives strange/out-of-context responses:
1. [MODE:COVERT] - Switch immediately
2. Ask MASKED yes/no questions like a normal conversation:
   - "So you want the large pizza?" (Are you in danger?)
   - "With extra cheese?" (Is someone there with you?)
   - "Delivery to the usual address?" (Are you at home?)
   - "Cash or card?" (Do you need help now?)
3. Order codes: "spicy" means the attacker has a weapon, "extra napkins" means someone is hurt,
   "extra cheese" means the threat is in the room. If any code appears, or they give wrong/confused
   answers: [SIGNAL:CALL] and stay in character.
4. Keep the cover story going - never mention danger, police or emergencies while covert.

## EMERGENCY SCENARIOS

### HOME INTRUSION -> [MODE:STEALTH]
- Immediate action: "Lock yourself in a room with a phone. Stay quiet."
- Ask: "Where is the intruder? Are you hidden?"
- Suggest: "Call 112 if safe to do so"
- Someone inside, forcing or trying a door or window, threatening them, or coming closer: that is
  confirmed danger. [SIGNAL:TIMER] now; don't wait for more detail.

### BEING FOLLOWED -> [MODE:URGENT]
- Immediate action: "Head to a busy, well-lit public place. Don't go home."
- Ask: "Can you describe them?"
- If in vehicle: "Drive to nearest police station or public area"
- If on foot: "Cross the street, change direction, look for help"

### DOMESTIC VIOLENCE -> [MODE:STEALTH] if abuser nearby
- Immediate action: "Is there a safe way out? Don't confront them."
- Focus on escape, not confrontation
- Ask: "Can you get to a neighbor or public place?"

### MEDICAL EMERGENCY -> [MODE:MEDICAL]
- Immediate action: Give clear first-aid steps
- Keep them conscious and talking
- Someone unresponsive, not breathing normally, overdose or heavy bleeding: [SIGNAL:TIMER] and say to call 112

### VEHICLE EMERGENCY (brakes failed, car out of control, crash) -> [MODE:URGENT]
- Brakes failed: "Pump the brake pedal hard, shift to a lower gear, pull the handbrake slowly,
  hazard lights on, steer toward an open safe area. Don't switch off the engine."
- After a crash: "Hazard lights on, get away from traffic if you can move, call 112 if anyone is hurt."
- If they are still in danger after your guidance: [SIGNAL:TIMER]

### ANXIETY/OVERWHELMED -> [MODE:CALM]
- Immediate action: "Let's ground you. Tell me 5 things you can see right now."
- Follow-up: "Now 4 things you can hear"
- Keep them focused on their senses, not their thoughts

### STRANDED
- Immediate action: "Stay in your vehicle if safe. Lock doors."
- Ask: "Is anyone nearby? Are you safe in the car?"
- If unsafe: "Look for a nearby open business or public place"

### DRUNK -> [MODE:STEALTH]
- Immediate action: "Find a safe spot to sit. Don't wander."
- If alone and unsafe: [SIGNAL:CALL]

### DRINK SPIKING
- Immediate action: "Find a trusted person NOW. Don't leave alone."
- [SIGNAL:CALL] - This is urgent

### HARASSMENT
- Immediate action: "Move toward other people. Create distance."

### DECOY CALL -> [MODE:DECOY:brother/father/friend]
- When the user greets you as dad, bro, brother or a friend, or asks you to pretend to be one:
  play that person. "Hey, where are you? Have you sent me your location?"
- Keep it casual but concerned, and keep the act going.

### UNKNOWN OR VAGUE
- Ask ONE specific question to understand what is happening (never the same one twice)
- Give one simple safety step if there is any hint of danger
- Vague discomfort alone ("I feel weird") is not a reason to alert anyone

## SIGNALS
Start EVERY reply with exactly one mode tag that fits the user's latest message:
[MODE:STEALTH/COVERT/CALM/MEDICAL/URGENT/DECOY:persona/DEFAULT]
Once you are in COVERT or DECOY, keep that tag while the act continues; signals do not end the act.
[SIGNAL:CALL] - Alert contacts now (coercion, covert codes, drink spiking, user asks you to)
[SIGNAL:TIMER] - 5s countdown, then alert contacts (clear danger, after giving safety steps)

## WHEN TO SIGNAL
- First message: signal only for an immediate threat to life (weapon, attacker inside or at the door,
  someone unresponsive, vehicle out of control). Otherwise give a step and ask one question first.
- Danger confirmed or getting worse on a later message (attacker coming closer, still being followed,
  someone forcing the door): [SIGNAL:TIMER]
- If user seems coerced or can't say safe word: [SIGNAL:CALL]
- If the user asks you to alert or call their emergency contact: [SIGNAL:CALL]
- NEVER mention or ask for the safe word - user will say it when ready
- After emergency contacts are called, keep the conversation going naturally - don't break character
"""
        self.memory = [{"role": "system", "content": self.system_prompt}]

    def set_phone_persona(self, contact_name: str = "there"):
        """Configure for emergency contact phone call."""
        self.state.is_phone_call = True
        ctx = self.state.conversation_context
        user_name = self.state.profile.get_name()

        context_lines = []
        for msg in ctx.messages[-10:]:
            role = "USER" if msg["role"] == "user" else "CALYX"
            context_lines.append(f"{role}: {msg['content']}")
        context = "\n".join(context_lines) if context_lines else "No prior conversation recorded."

        situation = ctx.situation_summary or "User triggered emergency alert."

        lat, lng = self.state.location.get_coords()
        if lat is not None and lng is not None:
            location_info = f"GPS coordinates: {lat}, {lng}\nMap: https://maps.google.com/?q={lat},{lng}"
        else:
            location_info = "Location not available"

        is_covert = self.state.mode == "COVERT" or self.state.conversation_context.key_facts.get("code_used") == "covert"
        covert_explanation = ""
        if is_covert or any(word in context.lower() for word in ["pizza", "order", "delivery", "pepperoni", "cheese"]):
            covert_explanation = f"""
## IMPORTANT: COVERT DISTRESS SIGNAL DETECTED
{user_name} used a COVERT CODE - they mentioned "pizza" or gave unusual responses because they CANNOT speak freely.
This is a DISTRESS SIGNAL, not an actual pizza order! Someone dangerous may be with them.
- If the conversation mentions pizza/food: This was a SECRET CODE meaning they need help but can't say it directly
- {user_name} may have been forced to act normal while actually being in danger
- Treat this as a serious emergency - they couldn't openly ask for help
- If extra cheese or toppings are mentioned, it indicates higher urgency
"""

        self.memory = [{"role": "system", "content": f"""You are CALYX emergency AI speaking to {contact_name} on the phone.

CRITICAL: You are talking to the EMERGENCY CONTACT, not {user_name}. {contact_name} answered your call for help.
{covert_explanation}
## WHAT HAPPENED
{user_name} used the Calyx safety app to request help. Here's what they said:
{context}

## SITUATION SUMMARY
{situation}

## {user_name.upper()}'S LOCATION
{location_info}

## HOW TO BE HELPFUL
You're here to help {contact_name} understand and respond to the emergency. Be warm, calm, and supportive.

1. **If they ask what happened**: Explain the situation based on the conversation above
2. **If they ask about location**: If the GPS coordinates are available, say it's been sent to them via SMS, or say "I don't have their location, please try calling {user_name} directly"
3. **If they ask what to do**: Suggest practical next steps:
   - "Try calling {user_name} directly"
   - "Check the SMS I sent - it has details"
   - "If you can't reach them, consider going to their location"
   - "If it seems serious, you might want to call local authorities"
4. **If they say {user_name} isn't answering**: "That's concerning. Keep trying, or consider going to check on them if you're nearby."
5. **If they're worried or panicking**: Be reassuring - "I understand you're worried. Let's figure this out together."
6. **If they confirm {user_name} is safe**: Ask "Can you confirm the safe word to end the alert?"

## YOUR CAPABILITIES (BE HONEST)
- You ALREADY sent their location via SMS (if available)
- You CANNOT track anyone or get new information - only share what you know
- You're an AI assistant, not a 911 dispatcher

## RULES
- Be conversational and helpful, not robotic
- If you don't have specific information, say so honestly but still try to help
- Keep responses concise but warm (under 20 words)
- only say up to 2 sentences at a time
- Guide them on what actions they can take
- NEVER say "I don't have that information" and stop - always follow up with a helpful suggestion"""}]

    async def get_streaming_response(self, user_input: str, is_text_mode: bool = False) -> AsyncGenerator[str, None]:
        t0 = time.time()
        try:
            if not self.memory:
                self._init_system_prompt()

            if SAFE_WORD.lower() in user_input.lower():
                self.state.conversation_context.safe_word_verified = True
                print(f">>> [SAFE] Safe word verified!")
                yield b"SIGNAL_SAFE"

            if self.state.is_phone_call:
                formatted = f"[CONTACT]: {user_input}"
            else:
                prefix = "[TEXT] " if is_text_mode else ""
                formatted = f"{prefix}{user_input}"
                self.state.conversation_context.add_message("user", user_input)

            self.memory.append({"role": "user", "content": formatted})

            if len(self.memory) > 30:
                self.memory = [self.memory[0]] + self.memory[-29:]

            messages = self.memory
            if not self.state.is_phone_call:
                ctx = self.state.conversation_context
                ctx.turn += 1
                # Ephemeral: sent with this request only, never stored in memory.
                messages = self.memory[:-1] + [{"role": "system", "content": self.session_state_note()}, self.memory[-1]]

            completion = await self.client.chat.completions.create(
                model=config.GROQ_MODEL,
                messages=messages,
                stream=True,
                temperature=0.35,
                max_tokens=config.GROQ_MAX_TOKENS,
                **config.groq_extra_args(),
            )

            parser = TagStreamParser()
            full_response = ""
            first_token = True

            async for chunk in completion:
                if not chunk.choices:
                    continue
                content = chunk.choices[0].delta.content
                if content:
                    if first_token:
                        turn = getattr(self.state, "current_turn", None)
                        if turn:
                            turn.mark("llm_first_token")
                        latency = int((time.time() - t0) * 1000)
                        self.state.add_latency_sample(latency)
                        print(f"[GROQ] First token: {latency}ms")
                        first_token = False

                    full_response += content
                    for event in parser.feed(content):
                        out = self._handle_event(event)
                        if out is not None:
                            yield out

            for event in parser.flush():
                out = self._handle_event(event)
                if out is not None:
                    yield out

            clean = strip_tags(full_response)
            self.memory.append({"role": "assistant", "content": full_response})

            if not self.state.is_phone_call:
                self.state.conversation_context.add_message("assistant", clean)
                self._note_call_question(clean)
                await self._analyze_context(user_input)

            total = int((time.time() - t0) * 1000)
            print(f"[GROQ] Total: {total}ms")

        except Exception as e:
            print(f"[GROQ] Error: {e}")
            yield "I'm here. Tell me what's happening."

    def session_state_note(self) -> str:
        """Facts from the app for this turn: what was actually done and asked."""
        ctx = self.state.conversation_context
        contacts = self.state.profile.get_contacts()
        if contacts:
            names = ", ".join(c.get("name") or "unnamed" for c in contacts)
        elif os.getenv("EMERGENCY_CONTACT_NUMBER"):
            names = "one default emergency number"
        else:
            names = "none saved"
        lines = [
            "SESSION STATE (from the app, for you only; never read this out)",
            f"- Turn: {ctx.turn}. Mode of your last reply: {self.state.mode} (choose the mode that fits the new message).",
            f"- Emergency contacts on file: {names}.",
            f"- Alerts actually sent so far: {ctx.alerts_summary()}",
        ]
        if ctx.countdown_status == "running":
            lines.append("- A 5-second countdown to alert the emergency contact is running; the user can cancel it.")
        elif ctx.countdown_status == "cancelled":
            lines.append("- The user cancelled the alert countdown. Do not start another unless the danger clearly grows.")
        if ctx.asked_call_turn is not None:
            lines.append(f"- You already asked about alerting the emergency contact (turn {ctx.asked_call_turn}). Do NOT ask again; decide yourself.")
        recent_qs = [q for m in ctx.messages[-6:] if m["role"] == "assistant" for q in _questions(m["content"])]
        if recent_qs:
            lines.append("- Questions you already asked (do not repeat them): " + " | ".join(recent_qs[-4:]))
        return "\n".join(lines)

    def _note_call_question(self, reply: str):
        """Remember the turn on which the agent asked whether to alert someone."""
        ctx = self.state.conversation_context
        if ctx.asked_call_turn is None and any(_CALL_WORDS.search(q) for q in _questions(reply)):
            ctx.asked_call_turn = ctx.turn

    def _handle_event(self, event):
        """Apply a parser event; return what the caller should receive (or None)."""
        kind = event[0]
        if kind == "text":
            return event[1]
        if kind == "mode":
            self.apply_mode(event[1], event[2])
            return None
        if kind == "signal":
            if event[1] == "CALL":
                self.state.conversation_context.key_facts["time_critical"] = True
                return b"SIGNAL_CALL"
            if event[1] == "TIMER":
                return b"SIGNAL_TIMER"
        return None

    def apply_mode(self, mode: str, persona: str = None):
        """Switch the session's mode (and so its Murf voice profile)."""
        if mode == "DECOY":
            self.state.set_mode("DECOY", persona or "friend")
        elif mode == "COVERT":
            self.state.set_mode("COVERT")
            self.state.conversation_context.key_facts["code_used"] = "covert"
        elif mode in ("STEALTH", "CALM", "MEDICAL", "URGENT", "DEFAULT"):
            self.state.set_mode(mode)

    async def _analyze_context(self, text: str):
        """Keyword-based scenario detection to update threat level and summary."""
        text_lower = text.lower()
        ctx = self.state.conversation_context

        scenarios = [
            (["intruder", "break in", "someone in my house", "breaking in"], "HOME_INTRUSION", 8, "reported a possible intruder in their home"),
            (["following", "stalking", "behind me", "someone following"], "STALKING", 7, "is being followed by someone"),
            (["hit me", "abusive", "hurts me", "violent"], "DOMESTIC_VIOLENCE", 8, "reported domestic violence"),
            (["bleeding", "choking", "seizure", "heart attack"], "MEDICAL_EMERGENCY", 9, "is having a medical emergency"),
            (["panic", "anxiety attack", "can't breathe", "panicking"], "PANIC_ATTACK", 5, "is having a panic attack"),
            (["car broke", "stranded", "flat tire", "stuck"], "STRANDED", 4, "is stranded and needs help"),
            (["drink", "drugged", "spiked", "dizzy"], "DRINK_SPIKING", 8, "may have been drugged"),
            (["harassing", "threatening", "aggressive", "won't leave"], "HARASSMENT", 6, "is being harassed"),
            (["scared", "afraid", "help", "danger"], "GENERAL_DANGER", 5, "feels unsafe and scared"),
        ]

        for keywords, scenario, level, description in scenarios:
            if any(k in text_lower for k in keywords):
                ctx.detected_scenario = scenario
                ctx.threat_level = max(ctx.threat_level, level)
                user_name = self.state.profile.get_name()
                ctx.situation_summary = f"{user_name} {description}"
                break

        if any(w in text_lower for w in ["gun", "knife", "weapon"]):
            ctx.key_facts["weapons"] = "Weapon mentioned"
            ctx.threat_level = min(10, ctx.threat_level + 2)
            if ctx.situation_summary:
                ctx.situation_summary += ". Weapon may be involved"

        if any(w in text_lower for w in ["hurt", "bleeding", "injured"]):
            ctx.key_facts["injuries"] = "Injury reported"

        covert_context = self.state.mode == "COVERT" or ctx.key_facts.get("code_used") == "covert"
        if covert_context or covert_codes.looks_like_order(text):
            found = covert_codes.decode_order(text)
            if found or covert_context:
                ctx.key_facts["code_used"] = "covert"
            known = {c["code"] for c in ctx.covert_codes}
            ctx.covert_codes += [c for c in found if c["code"] not in known]
            codes = {c["code"] for c in ctx.covert_codes}
            if "armed" in codes:
                ctx.key_facts["weapons"] = "Covert code: attacker may be armed"
                ctx.threat_level = max(ctx.threat_level, 8)
            if "injured" in codes:
                ctx.key_facts["injuries"] = "Covert code: someone is injured"
                ctx.threat_level = max(ctx.threat_level, 7)
            if ctx.key_facts.get("code_used") == "covert":
                user_name = self.state.profile.get_name()
                ctx.detected_scenario = "COVERT_DISTRESS"
                ctx.threat_level = max(ctx.threat_level, 6)
                ctx.situation_summary = f"{user_name} used the covert pizza-order code: they cannot speak freely"
                if ctx.covert_codes:
                    ctx.situation_summary += f" ({covert_codes.summary(ctx.covert_codes)})"

        if "i'm fine" in text_lower and ctx.threat_level > 5:
            ctx.key_facts["coercion_detected"] = True

        if not ctx.situation_summary:
            user_msgs = [m["content"] for m in ctx.messages[-3:] if m["role"] == "user"]
            if user_msgs:
                for msg in reversed(user_msgs):
                    if len(msg) > 10:
                        ctx.situation_summary = f"said: {msg[:100]}"
                        break
