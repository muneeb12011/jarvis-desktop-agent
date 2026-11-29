"""Fix typos in typed requests before Zuvo acts on them (user ask, 2026-11-29: "if he texts unclearly, correct it").

"opne gmial and show me tomorow emials" ran as written: the fast path didn't recognise it, tools keyed on words
("email", "linkedin") didn't load, and the model had to guess. Now a typed request is corrected first, in code, in
well under a millisecond, and the HUD says what it read ("Read as: open gmail and show me tomorrow emails").

Safe by design:
  - only words close to a command word (open, email, linkedin, tomorrow, recruiter...) are changed, one or two
    letters off, and only when one fix is clearly best;
  - real English words that happen to be close ("clone", "sand", "main") and Roman Urdu ("kholo", "bhejo")
    are never touched; the list of protected real words was made from an English word-frequency list;
  - nothing inside quotes, links, email addresses, file paths, @names, numbers or code; no names (Capitalised
    words) unless they are an app or site name; no Urdu script; voice requests are left alone (speech-to-text
    makes different mistakes);
  - if most of the words (over 60%) would change, it's probably another language: nothing is changed.

JARVIS_TYPOFIX=off turns it off.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

TARGETS = frozenset("""
about after again agenda always answer anything application apply because before bluetooth brightness calculator
calendar call chat check chrome client clients close comment comments companies company connection connections
continue contract copy could create delete desktop discord documents downloads draft email emails evening every
everyone everything excel explain explorer facebook file files find fiverr folder forget founder founders
freelance friday github glassdoor gmail google hiring important inbox indeed instagram interview invoice job
jobs latest launch lead leads linkedin mail mails maximize meeting meetings message messages minimize monday
month morning move music mute netflix never new next note notepad notes open opportunities opportunity outlook
page paste pause payment people person photo photos pictures play please portfolio post posts powerpoint
previous profile project projects proposal read really recent recruiter recruiters remember remind reminder
rename reply resume run saturday save schedule screenshot search send senior seniors settings should show slack
someone something song songs spotify start stop summarize summary sunday tab tabs teams telegram their there
these those thursday today todays tomorrow tonight translate tuesday twitter type unmute unread upwork video
videos volume wednesday week weekend whatsapp which wifi window windows word would write yesterday youtube zoom
""".split())

# Apps and sites: corrected even when typed with a capital ("Linkdin", "Whatsap").
BRANDS = frozenset("""
linkedin facebook instagram whatsapp twitter youtube google chrome notepad excel word powerpoint outlook teams zoom
slack discord telegram github spotify netflix upwork fiverr indeed glassdoor gmail calculator
""".split())

# Common misspellings that are frequent enough on the web to look like words; always fixed.
MISSPELT = {
    "tommorow": "tomorrow", "tommorrow": "tomorrow", "tomorow": "tomorrow", "tmrw": "tomorrow", "tmr": "tomorrow",
    "calender": "calendar", "recieve": "receive", "teh": "the", "wich": "which", "thier": "their",
    "untill": "until", "adress": "address", "emial": "email", "emials": "emails", "seach": "search",
    "serach": "search", "opne": "open", "linkdin": "linkedin", "linkden": "linkedin", "watsapp": "whatsapp",
    "whatsap": "whatsapp", "gmal": "gmail", "gmial": "gmail", "yt": "youtube", "msg": "message", "msgs": "messages",
    "recuiter": "recruiter", "recuiters": "recruiters", "intrview": "interview", "resum": "resume",
}

# Real words (from an English frequency list) and Roman Urdu that are close to a command word: never changed.
KEEP = frozenset("""
aaj aap abhi accha acha agar asap aur band batao bhai bhejo bhi bro btw chalao chalo dekho dhoondo do dobara ek
haan hai hain hello hey hi hum inko jaldi jarvis jee ji ka kab kahan kaise kal karo ke kholo ki ko koi kuch kya
kyun lekin likho lol mera mere meri mujhe nahi nhi nova ok okay parho phir pls plz sab se sunao talash teen
theek thik thx toh tou tum unko usko wala wali wapas yaar yo zara zuvo
abbott abduct abort abou abound abrupt abs accent accompanies accompany acreage adhere adrift aether against age
ageing agency agendas agents aiding ailes ailing aiming airing airways aisles alain albans aliens all alleys
alloys altars alter alters amanda amends amount amply anakin anew angler answered answers antler antwerp anyways
appease apple appleby apples applications aptly arafat arrays artery arun ascend ascent assays assume aster
asunder atop attain attest ave avenging avery aways bab babs bail ball banter bargain baring barter batter
baxter bead beads beams beards beating beatings beaver became become bedford beefing beeping behind belfort
belting bend benson bering betting beverly beware bibles biking bile bind birding biting bitter black blacks
bleeds blends blouse blunder blunders boasts bob bobs bolder bong boogie boom boosts border borges boring
boulder boulders bouncer bouncers bounded bout bread breads breath breathe brenda bridal brightens brightest
brunch buford bun burning bute cab cabs cage cahill cal calc calculate calculated calculates calculation
calculators calder cale calendars calf cali callan calle called caller callie callin calls callum calm calmly
canopy canter caring carl carole carson carter caste caster castes castle cat cause caused causes cave celery
celeste cell cement cements censor censors cha chad chae chai chairing chalet cham chan chant chants chao chap
char charing chart charts chas chaste chats chatty chau chaz cheat cheated cheater cheats checked checker checks
checkup cheek cheeks cheeky cheese cherie chet chick chicks chiles chiming chirping chit chock choose choppy
chose chosen chow chroma chrono chuck chucks chucky citing clack clause clay cleans cleanse clears cleats cleave
clement clements clever clings clint clone cloned clones clos closed closely closer closes closest closet
closets closeup closure clothe clove clover cloves coasts coat coates cob cody cofounder cogent coiled cold
colder coll collection collections column comets command commands commence commences commend commented commenter
commenters commit commits common commons commune communes compact companion companions compaq compare compares
compass complies comply conception conceptions concoction conduction confine cong congestion connecting
connective connector connectors conning consent consents construct contact contacts content contention contents
continual continued continues continuum contra contracted contractor contracts contradict contrary contrast
contrasts convection convent convention conventions conviction convictions convince conway cooled cop copa copd
cope copley cops cord cornet corning correction corrections corset cortes cory cost costas costs cosy cote
coulda couldn couldnt counter counteract counters couple coupled couture cove covent coy cozy craft crafts
crafty crate crater crates creamed creamer creams creamy crease creases created creates creatine creative
creator creature cremated creole crescent crested crests crete critter croats crosse crunch cull curate curing
cute cutest cuttings dab dabs daft daring dave dead deadly dearly dearth debate deceit december decent deeming
deeply defile deflate delegate deleted deletes deleting deluge deluxe demand denier deniers denote denotes
denver deplete depleted deploy derail descent desktops desoto detail details detest devious devote dew dieting
dilute dining discard discern distort divers divert diving dob document documented doings dong dongle donning
doodle doom dorset dost dove downing download downloaded drafted drafts dread dreads dreams dreamt dressage
drift drifts dun dundas duplication durant during earning easter eatery eating eek ellery eloise emailed emerson
emery emil emitter employer enamel enclose end energy entail entails eun evading evelyn evenings evenly ever
evermore evers everton everyones evoking exceed excels except excess exclaim exiles expel explained explains
explode exploded explodes exploit explore explored explorers explores exporter ext eyeing fab fables facile fail
failed fails fairing fall falter faraday faring fasted fasten faster fastest father fatter fattest fave fealty
feeder feeding feeling feelings feller fend fender fenders ferret fever fevers few fibers fibres fickle fiddle
fide fie fielder fields fiend fiends fife fifi fil filed filet filing fill filled filler fillers fillet fillets
fillies fills film filmed films filter filters fin fina finale finder finders finds fine fined fines finest fink
finley finn fins fire fires firing fishes fitter fittings five fiver fives fixes fixing fixtures flack flanders
fleeting fliers flies flinders flounder flower fluent fob fodder foiled folded folders foles fond fondly fong
footer forage forays forbes forced forces forcing ford forego forest forfeit forge forged forgery forges forgets
forging forgot forked format formed former forming forrest foster fought fouled founded foundry fourier fournier
fowler freddy freelancer freelancers freeland freely frida fridays fridge frieda friend frills frisky frizzy
fuller fun fund funded funders futile gab gage gaggle gail gain gall galway garment garter gave gawain geek
geforce gemini genome getting ghosts ghouls gideon giggle gilead giles gilles givers giving glenda glitter
gnomes gob gobble goggles goings golden golfer gong goodie googled gorges gould gove graft grafts grail grease
greater greatly greats greeting greetings grenade gun gundam hab habs hail hailing hails hall hallways halter
happily harding harming haste hasten hat hating hatter hauser have having hazing head heads healey hearing
hearth heating heck heir helene henson herding here herring hew hideo hideous hiding hiking hind hindered
hinting hissing hitter hitting hob holden holder holders holger holler homing hong honing hoping hornet hose
host hosts hotels hounded hove how hun hurling hurting hype hyping ideally ile imessage implication importance
importantly importing impotent inbred ind indebted indented indexed indexes indies induced inmate intend
interviewed interviewee interviewer interviews invite invoices invoke involve ironing irving ismail iverson
ivoire jab jabs jacobs jail jails jeb jenson jerome jew jib joe joes jog joh joining joists jon jong joo jor jos
joss jot joy joys jun junior juniors jute keating keeping kew kiddos kind kindred klay knew knight kong kraft
krause kun lab labour labs lack lad lads lament largest larson lasted lately latent latter lattes launched
launcher launches launder lay laymen layout lea leaded leader leaders leaf leafs leah leak leaked leaks lean
leaned leans leap leaped leaps lear learns lease leased leases leaved leaves lectures led leds leed leeds leek
legally leland lend lends lenore lepage lesson letting leveling lever levers lew lewd lifter lightness liking
lilies lind lining linked linkin litter livers livery living load loader loads loaning lob long longs loom lord
lose lost louder love lowest lun lunch luring lute mab macbook mage magenta mai maia maid maids mailed mailer
maim main mainly mains mair mais majlis mal malays mali mall malls mammary manila manning maples marius marking
massage massaged massages master mate mating matter maul maxime maximise maximized maximizes mayday mccall mead
meaning meanings measly meek melting member menace mend mending mentor mentors merging merton messaged messes
messing metering mew midday mil milder mile miles mind minded minimise minimized minimizes mining minnow minnows
minute mite mixing mixtures moaning mob mobs mocking mode moe mojave molded molding mole moment moments monash
mondays mong monkey mont monte monthly months monty monuments mooring mopping moraine more mornin mornings
morphing morrow mosaic most mote motels moth motive mould moulds mounting mounts mourning mouth mouths mov moved
mover movers moves movie movies moving mowing mulder mule mun munich muse musica musical musik musing muslim
muslin muster mut mutate muted mutt mutter mystic nab nail nails nantes nasser nate natwest nausea nave naw nea
nearer nearly neat neatly neb nec ned nee needing neeson neet neg neh nel nelson neo nep ner nerves nes nest
nesting net nether netting neu neuer neuter nev neve newer news newt nex ney nez nile niles nite nob nobles node
nodes noe noises nome none noodle nope nord norte nose noses not notches noted nother nothing notice notices
notify notre nots notts novels novice now noyes nsw nun nxt obs oilers older omen ong ope opec opel opened
opener opengl opening openly opens opportunist orally ord oren orient ornate ost others outdoor ove oven
overdone overly owen owning oxen pace pag pager pages paget paige pail pairing palate pale pall pane pape pardon
pare parent parse parser parson parsons parte parted parton pascoe passage passages passed passer passes past
pasta pasted pastel pastels pasteur pastime pastor pastry pasts pasture pastures pasty pate patent paterson
patient patted patten patter paulie paulsen pauper paused pauses pave pavement pay payments payout pearce pearly
pearson pease pebble peddle pederson peeing peek peeked peeking peeling peeping peering pen penile pension
peoples percent period perrin persia persian persie persona personal personas persons peruse pest pests peterson
petting pew peyton phage phat phones photon photons phrase picture pictured pierson pigment pile piles piling
pimple pining piping pla plague plan planck plaster plat plates platte playa played player playin plays plead
pleaded pleads pleas pleased pleaser pleases pleasure pleated pledge ploy plunder ply poet poets points poison
ponder pong pont poodle port portfolios porting ports pos pose poses posh posit posits posses postal posted
poster posters postures pot pots potts pounded pounder pout powder prague praise pray precious prefect pregame
prelate preppy present presse preston presume presumed prevent previews previously prison product products
profane profiled profiles profit profited profits projected projector projectors promise promos pronto propel
proposals propose proposed proposes prospect prospects prost protect protects protest protests proto proton
protons proust provide psst pst pun punctures purple quotes rab rad raft rafters rage rail rails railways rally
ran rarest raster raunchy rave rea reade reader readily reads ready reagent real reality realms realty realy
reap reaped reapply rear reared reason rebate rebuke recall recalls recast recede receipt recently recess
recluse recount recreate recruit recruited recruits red redd redmond reduce reed reek reeling refine refined
reform refuge refund refuse refute regain regard regent regents regime regina reheat reid reilly reindeer reiner
reject rejects relate relaunch release relied reload rely remade remain remainder remained remains remake remand
remanded remembered remembers reminded reminders reminds remiss remixed remove ren renamed renard renata renato
render rennie renoir renting reopen repaid repay repayment repeat repent replay replays replete replication
repost repute reread resale reschedule rescind rescue research resent resents reside resins restart resting
result resumed resumes retail retails retake retard reticent retina revamp reverb revere revert reward rewind
rework rewrite riders riding rifles rin rind ripley rising rite ritter rivera rivers road roasts rob robs rodent
roller ron room rote rounded rounder rounders routes rove royally rub rue rug rui ruin rum rune rung runs runway
rus rustic rut ryerson sab sack sade sae safe safest sage sail sails sake sale salient salter salve same sand
sandal sandor sane sang sanjay saturdays saunders sav savage saved saver savers saves savile savior saviors
scarce scheduled scheduler schedules scones scorch screenshots seams seamus searched searches seared searle
season seating second sector sectors sed seed seeding seeing seek seeking seeming seeping seething sen sena
senate senator senators sendai sender sends seng senile senor sens sensed sensor sensors sensory sent seong
serious sermon server servings sesame setting settling sever severe severing severn sew sexier sexting shack
shacks shadow sharing shat shave shaved shaven shaver shaves shaw sheeting shield shining sho shoals shoe shoo
shoots shop shopify shot shou shoulda shoulder shouldnt shouted shouts shoved showed shower shown shows showy
shroud siding silent simeon simone sind sing sings siting sitter sitting sizing slacker slacks slates slave
slaves slay sleaze slick slings slop slow smack smacks smalls smart smarts smelting smiles smooth smoothing
snack snacks snails snatch snd snow sob sobs softer solace solder soldier solver someones somethin somethings
son sona sono sons sony soothing sop sorbet sorting sounded sounders soundly sounds sow sowing sparse sparta
specify spend spends sphere sponge sponges spongy sports spotty spouse spread spring sprite stab stabs stack
stacks stairs star starch stare stared stares stark starks starlet starr starry stars started starter startle
starts startup starve starz stat staunch stave staves steaks steals steamy step stewart stiles stings sto stomp
stones stoop stoops stops stow stp strait strat strata streams string strings strong stuart sturdy sturt suave
submarine subway sugary summaries summarily summarise summarised summarized summarizes summer summers sun sundae
sundays sundry sung sunnah supply swartz swatch swindon swings sword swords tables taboos tac tad tae tag tags
tahrir tai tail tails taj tak tal tall tam tamils tan tans tao taos tap tape taps tar target tart tas tass taste
tasted taster tastes tat tats tau tax tay taz tba tbs team teamed tears teas teases teeming teething telegrams
telegraph temple tencent tend tensor terms testing texans text texting thames that theatre thebes thee theirs
theme themed themes thence theorem theory ther thereby therein thereof thereon theres theresa therese thereto
thermo theron theses theseus thesis theyre theyve thongs thorne thorpe thos thread three threes throes throne
thunder thursdays tiered tightness tile tiles tiling timing tiring titles toasts toda toggle tong tongs toning
top torment torments totals tote totes trails trams translated translates translator tread treads treated treats
treaty trite trotter tub tubs tuesdays tun turing turning tweaks tweeter tweeting twisted twister tye tyne typed
types typo tyre uab uganda undead unease uneven unheard unimportant unites unload unreal unrest unsure upstart
upward urn ute vail vending vendor vendors venting vernon version very vetting vide viking vile vimeo vipers
voided volker volumes vote voters votes wage wail waite waited waiter walkways wall walter ward waring warning
waste wasted wastes wave weak weaken weakened weakens weakly weaver wechat wednesdays wee weed weeding weekends
weekly weeknd weeks weep weeping welder werent werk wesson wetter wetting what where wheres whining whirling
white whiter whites whitey whiting whose widens widow widows wife wii wiki wilder wile wiles wilkes willow
willows wind winded winder windsor winslow winter winton wiping wiring wisdom wither witted witten wold wonder
wonders wong wood wor worded wording words wore worf work worked working world worlds worm worn wort woulda
wouldn wouldnt wouldve wound wounded wounds wraith wreath wrists writ writer writers writes written wrongs wrote
yall yearly yew yonder yong yost younger youtuber youtubers yun zoning zoo zoomed zooms zoos
""".split())

_SKIP = re.compile(r"(\"[^\"]*\"|“[^”]*”|'[^']{2,}'|`[^`]*`|https?://\S+|www\.\S+|\S+@\S+|[A-Za-z]:\\\S*|\S*[/\\]\S*|@\w+|#\w+)")
_WORD = re.compile(r"[A-Za-z][A-Za-z']*")
_URDU = re.compile(r"[\u0600-\u06FF]")


def enabled() -> bool:
    return os.environ.get("JARVIS_TYPOFIX", "on").lower() != "off"


def _dist(a: str, b: str, cap: int) -> int:
    """Edit distance with swapped letters counted once (opne -> open), stopping early past `cap`."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2: list[int] | None = None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if prev2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > cap:
            return cap + 1
        prev2, prev = prev, cur
    return prev[-1]


@lru_cache(maxsize=4096)
def _best(word: str) -> str:
    """The command word this is a typo of, or '' when it isn't clearly one."""
    if word in MISSPELT:
        return MISSPELT[word]
    if len(word) < 4 or word in TARGETS or word in KEEP:
        return ""
    cap = 1 if len(word) <= 5 else 2
    scored = sorted((_dist(word, t, cap), t) for t in TARGETS if abs(len(t) - len(word)) <= cap)
    scored = [s for s in scored if s[0] <= cap]
    if not scored:
        return ""
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        # A tie: keep the one with the same first letter if only one has it, else leave the word alone.
        same = [t for d, t in scored if d == scored[0][0] and t[0] == word[0]]
        return same[0] if len(same) == 1 else ""
    best = scored[0][1]
    if scored[0][0] == 2 and best[0] != word[0] and best[-1] != word[-1]:
        return ""  # two letters off AND both ends differ: too far to be sure
    return best


def _fix_words(chunk: str, at_start: bool, changes: list[tuple[str, str]]) -> str:
    out, last = [], 0
    for n, m in enumerate(_WORD.finditer(chunk)):
        w = m.group(0)
        out.append(chunk[last:m.start()])
        last = m.end()
        low = w.lower()
        capital = w[:1].isupper() and not (at_start and n == 0)
        if w.isupper() and len(w) > 1 or any(c.isupper() for c in w[1:]):
            out.append(w)  # IBM, iPhone, McKinsey: not ours to change
            continue
        fix = _best(low.replace("'", "")) if "'" not in low or low.endswith("'s") else ""
        if fix and capital and fix not in BRANDS:
            fix = ""  # "Sara", "Opne Ltd": a name, maybe
        if not fix or fix == low:
            out.append(w)
            continue
        if fix in BRANDS:
            new = fix
        elif w[:1].isupper():
            new = fix[:1].upper() + fix[1:]
        else:
            new = fix
        changes.append((w, new))
        out.append(new)
    out.append(chunk[last:])
    return "".join(out)


def fix(text: str) -> tuple[str, list[tuple[str, str]]]:
    """(corrected text, [(typed, fixed), ...]). Returns the text unchanged when there's nothing clear to fix."""
    t = text or ""
    if not enabled() or not t.strip() or len(t) > 400 or _URDU.search(t):
        return t, []
    if re.search(r"[{};=<>]|def |function |\bimport\b", t):
        return t, []  # looks like code
    changes: list[tuple[str, str]] = []
    pieces, last = [], 0
    for m in _SKIP.finditer(t):
        pieces.append(_fix_words(t[last:m.start()], last == 0, changes))
        pieces.append(m.group(0))
        last = m.end()
    pieces.append(_fix_words(t[last:], last == 0, changes))
    words = len(_WORD.findall(t))
    if not changes or len(changes) > max(2, 0.6 * words):
        return t, []
    return "".join(pieces), changes


def note(changes: list[tuple[str, str]], fixed: str) -> str:
    return f"Read as: \u201c{fixed}\u201d" if changes else ""
