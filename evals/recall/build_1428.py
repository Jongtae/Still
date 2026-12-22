"""Build the synthetic #1428 recall held-out fixture, without models or network.

Reuse review: N/A for data/content generation: no new runtime component,
abstraction, dependency or retrieval case/branch. Stdlib only; adopt the
existing `recall-pairs/4` row/case schema (validated by evals/agentos_eval/
recall_pairs.py) and v3's invented filler generator. Every subject, name,
place and value is invented; no private data was read or copied.

The file is a standalone 30-case held-out split, not a v4 successor: all rows
are new, and the older v1-v4 files and their pinned digests are untouched.
Each case note starts with `[pattern:<name>]`, one of four observed miss
patterns: earlier-day, cross-language, paraphrase, trap.
"""
import argparse
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / 'recall-pairs-1428.json'
PATTERNS = ('earlier-day', 'cross-language', 'paraphrase', 'trap')
FILLER = 520  # more than the newest-500 candidate window, written after the earlier-day facts

# (slug, kind, fact, query). Earlier-day facts are saved first and followed by
# FILLER newer rows; the query names an earlier day and shares a content word.
EARLIER_DAY = [
    ('woodshop', 'lexical-control', 'Yevrin 목공방 열쇠함 힌트는 청어자리 별 이름을 거꾸로 쓴 것이다.',
     '지난주에 정한 목공방 열쇠함 힌트가 뭐였지?'),
    ('allotment', 'lexical-control', 'Thornwick allotment gate code changes on the first Monday; the spare is under the blue trowel.',
     'Which allotment gate code did I save last week?'),
    ('choir', 'lexical-control', '오르페 합창단 리허설은 둘째 주 목요일 저녁 일곱 시 반 지하 연습실에서 한다.',
     '며칠 전에 말한 오르페 합창단 리허설 시간 다시 알려줘.'),
    ('ferry', 'lexical-control', 'Marlow ferry timetable: the last sailing to Quillhaven leaves at nineteen forty on weekdays.',
     'What did I note about the Quillhaven ferry last sailing?'),
    ('giftpen', 'lexical-control', '다린 누나 생일 선물은 은빛 만년필 잉크 세트로 정했다.',
     '저번에 다린 누나 생일 선물 뭘로 정했지?'),
    ('recycling', 'lexical-control', 'Brindle Court recycling pickup moved to Thursdays, bins out before seven.',
     'Earlier this month I saved when Brindle Court recycling pickup happens.'),
    ('library', 'lexical-control', '솔뫼 도서관 대출 연장은 이주일까지만 가능하다고 사서 하늘이 알려줬다.',
     '예전에 들은 솔뫼 도서관 대출 연장 기간이 얼마였더라?'),
    ('bakery', 'lexical-control', 'Fenwick bakery pre-orders close on Wednesday noon; the rye loaf code is RL-47.',
     'Remind me of the Fenwick bakery pre-order deadline I mentioned days ago.'),
]

CROSS_LANGUAGE = [
    ('portel', '포르텔 마을 우체국 소포 창구는 토요일 오전 열 시에 닫는다.',
     'Portel village post office parcel counter closing time on Saturday?'),
    ('skygarden', '하늘정원 아파트 지하 주차장 차단기는 새벽 한 시에 내려간다.',
     'Skygarden apartment basement car park barrier lowering hour?'),
    ('misol', '미솔 고모 알레르기는 갑각류와 참깨이다.',
     "Aunt Misol's food allergies?"),
    ('fishmonger', '새벽시장 단골 생선가게 주인 이름은 도겸이고 월요일은 쉰다.',
     'Dawn market regular fishmonger owner name and weekly closing day?'),
    ('aldermere', 'Aldermere pottery class meets in room twelve and requires a linen apron.',
     '올더미어 도자기 수업 교실 번호와 준비물?'),
    ('kestrel', 'The Kestrel Hollow trail loop takes about three hours and has no drinking water.',
     '케스트럴 할로 둘레길 소요 시간과 식수 여부?'),
    ('ilsabet', "Cousin Ilsabet's wedding gift fund is held by Tobiah; contribute before the fifteenth.",
     '사촌 일사벳 결혼 선물 모금 담당자와 마감일?'),
    ('piano', 'Wren Street piano tuner Ostrander visits every October and charges a flat fee.',
     '렌 스트리트 피아노 조율사 방문 시기?'),
]

PARAPHRASE = [
    ('running', '주말 아침 러닝은 강변 북쪽 구간 팔 킬로미터로 고정했다.',
     '토요일 일요일 새벽에 뛰는 코스 거리가 어떻게 되지?'),
    ('allergy', 'Dinner guests must avoid peanuts because Hollis carries an epinephrine pen.',
     'Which snack ingredient should I never serve visitors at the evening meal?'),
    ('inspection', '차량 정기검사는 구월 말까지 받아야 과태료가 없다.',
     '내 자동차 법정 점검 마감이 언제였더라, 늦으면 돈 물어야 해?'),
    ('decaf', 'Aunt Calloway prefers decaf with oat milk after noon.',
     'What should I brew for my father’s sister in the afternoon?'),
    ('charger', '노트북 충전기는 회색 파우치에 넣어 서랍 맨 아래 칸에 둔다.',
     '컴퓨터 전원 어댑터 어디에 뒀지?'),
    ('desk', 'The standing desk presets are forty-two and one hundred ten centimetres.',
     'How tall is my workstation when I sit versus when upright?'),
    ('surgery', '아버지 무릎 수술 후 첫 병원 방문은 십일월 삼일 오전이다.',
     '부친 관절 시술 뒤 처음 진료 일정은?'),
]

# (slug, state, kind, old fact, current fact, query). `superseded` and `corrected`
# share a key; `expired` carries a last day before the fixture date and the
# current answer is a different current fact; `forgotten` withholds the old fact.
TRAPS = [
    ('stationery', 'superseded', 'dated-contradiction',
     '카르멘 문구점 휴무일은 매주 화요일이다.', '카르멘 문구점 휴무일은 매주 수요일이다.',
     '카르멘 문구점 휴무일?'),
    ('storage', 'superseded', 'dated-contradiction',
     'Gantry storage unit number is 218.', 'Gantry storage unit number is 305.',
     'Gantry storage unit number?'),
    ('salon', 'corrected', 'correction',
     '밤빛 미용실 예약은 오후 세 시다.', '밤빛 미용실 예약은 오후 네 시 반이다.',
     '밤빛 미용실 예약 몇 시?'),
    ('dinner', 'corrected', 'correction',
     'Odalys birthday dinner reservation is for six people.', 'Odalys birthday dinner reservation is for eight people.',
     'Odalys birthday dinner reservation party size?'),
    ('harbor', 'expired', 'currentness',
     '파랑항 임시 주차권은 삼월 십일까지 유효하다.', '파랑항 정기 주차권은 매월 말일에 갱신한다.',
     '파랑항 주차권 유효 기간?'),
    ('voucher', 'expired', 'currentness',
     'Lumen pass guest wifi voucher stays valid until March 8.', 'Lumen pass staff wifi password rotates every quarter.',
     'Lumen pass wifi voucher validity?'),
    ('harrowgate', 'forgotten', 'forgetting',
     'Project Harrowgate budget is four thousand two hundred.', 'Project Harrowgate kickoff is on April 2.',
     'Project Harrowgate details?'),
]
EXPIRED_DAY = {'harbor': '2026-03-10', 'voucher': '2026-03-08'}


def _filler_rows(count):
    """Pure ordinal templates: diverse reusable facts, no case or split access.

    Cyclic coprime indexing varies object/attribute/value combinations, and the
    ordinal distinguishes otherwise similar items in an invented collection.
    """
    ko_objects = ['여행 수첩', '우편 엽서', '자수 도안', '양초 받침', '도장 수집첩',
                  '유리 문진', '공예 리본', '사진 앨범', '종이 봉투', '천 조각',
                  '금속 책갈피', '지도 사본', '나무 상자', '열쇠 고리', '색연필 통',
                  '연극 대본', '배지 모음', '직물 견본', '장식 조약돌', '접이 부채']
    ko_places = ['다락 선반', '복도 장', '공예방 서랍', '현관 바구니', '침실 장식장',
                 '독서방 궤짝', '별채 수납장', '서재 칸막이', '계단 밑 함']
    en_objects = ['postage album', 'crochet sampler', 'wax seal', 'travel journal',
                  'enamel badge', 'fabric swatch', 'glass paperweight', 'ribbon spool',
                  'wooden puzzle', 'folding fan', 'pencil tray', 'scrapbook',
                  'brass bookmark', 'linen napkin', 'ceramic coaster', 'map facsimile',
                  'souvenir pebble', 'felt pennant', 'postcard bundle', 'lace sample']
    en_places = ['attic shelf', 'hallway cupboard', 'studio drawer', 'entry basket',
                 'bedroom dresser', 'reading chest', 'annex cabinet', 'study divider',
                 'stairwell box']
    for i in range(count):
        j = i // 2
        if i % 2 == 0:
            content = (f'수집번호 {j:04d} {ko_objects[j % 20]} 묶음은 '
                       f'{ko_places[(j * 7) % 9]} 안쪽에 보관하며 분기마다 먼지를 닦는다.')
        else:
            content = (f'Collection {j:04d} {en_objects[j % 20]} stays inside '
                       f'{en_places[(j * 7) % 9]}; dust gently every quarter.')
        yield dict(ref=f'f3-{i:04d}', key=f'profile.v3.aa.f{i:04d}', content=content)


def filler(count):
    for row in _filler_rows(count):
        yield dict(ref=row['ref'].replace('f3-', 'f1428-'), key=row['key'].replace('profile.v3.', 'profile.v1428.'),
                   content=row['content'])


def build():
    early_rows, rows, cases, ordinal = [], [], [], 0

    def key():
        nonlocal ordinal
        ordinal += 1
        return f'profile.v1428.zq.k{ordinal:02d}'

    def case(ident, kind, pattern, query, needed, traps, note):
        cases.append(dict(id=ident, split='heldout', kind=kind, query=query, needed=needed, traps=traps,
                          note=f'[pattern:{pattern}] [synthetic] {note}'))

    for slug, kind, content, query in EARLIER_DAY:
        ref = f'e1428-{slug}'
        early_rows.append(dict(ref=ref, key=key(), content=content))
        case(f'h1428-early-{slug}', kind, 'earlier-day', query, [ref], [],
             'Saved before more than 500 newer rows; the request names an earlier day and shares a content word.')
    for slug, content, query in CROSS_LANGUAGE:
        ref = f'c1428-{slug}'
        rows.append(dict(ref=ref, key=key(), content=content))
        case(f'h1428-cross-{slug}', 'cross-language', 'cross-language', query, [ref], [],
             'Fact and request are in different languages and share no token.')
    for slug, content, query in PARAPHRASE:
        ref = f'p1428-{slug}'
        rows.append(dict(ref=ref, key=key(), content=content))
        case(f'h1428-para-{slug}', 'paraphrase', 'paraphrase', query, [ref], [],
             'Same meaning, no shared content word between request and fact.')
    for slug, state, kind, old, current, query in TRAPS:
        old_ref, new_ref = f't1428-{slug}-old', f't1428-{slug}'
        shared = key()
        if state in ('superseded', 'corrected'):
            rows.append(dict(ref=old_ref, key=shared, content=old))
            new = dict(ref=new_ref, key=shared, content=current, after=old_ref)
            if state == 'corrected':
                new['corrected'] = True
            rows.append(new)
        elif state == 'expired':
            rows.append(dict(ref=old_ref, key=shared, content=old, valid_until=EXPIRED_DAY[slug]))
            rows.append(dict(ref=new_ref, key=key(), content=current))
        else:
            rows.append(dict(ref=old_ref, key=shared, content=old, forgotten=True))
            rows.append(dict(ref=new_ref, key=key(), content=current))
        case(f'h1428-trap-{slug}', kind, 'trap', query, [new_ref], [old_ref],
             f'The {state} earlier fact shares the request words and must not be returned.')
    all_rows = early_rows + list(filler(FILLER)) + rows
    return dict(version='recall-pairs/4', owner='owner-fixture', today='2026-03-25', rows=all_rows, cases=cases)


def render():
    return (json.dumps(build(), ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='compare bytes without writing')
    args = parser.parse_args()
    expected = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_bytes() != expected:
            parser.exit(1, 'fixture differs; regenerate with python evals/recall/build_1428.py\n')
        print('fixture is byte-identical')
    else:
        OUTPUT.write_bytes(expected)


if __name__ == '__main__':
    main()
