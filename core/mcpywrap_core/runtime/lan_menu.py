"""本地联机的有限菜单状态识别。只从本次客户区观测选择操作。"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Action:
    kind: str
    text: str
    point: tuple


def compact(text):
    return re.sub(r'\s+', '', text).casefold()


def host_match(text, player):
    # 仅消除像素字体中已观察到的字形混淆，不使用编辑距离补齐或截断身份。
    # 已实机观察：中文卡片的‘的世界…’会被英文OCR识别为独立的fit...。
    # 仅去掉这个确定后缀，完整玩家身份仍逐字符匹配，歧义仍由choose拒绝。
    text = re.sub(r'\s+fit(?:\.{3}|…)$', '', text, flags=re.IGNORECASE)
    text = re.sub(r'\s+fit\.$', '', text, flags=re.IGNORECASE)
    text = re.sub(r'[^a-z0-9]', '', text.casefold().replace('ø', '0'))
    player = re.sub(r'[^a-z0-9]', '', player.casefold())
    equivalents = {'0': '03ob', '1': '1il', '4': '4a', '8': '8sa', '5': '5s', '6': '6s', '9': '93'}
    return (bool(player) and text[len(player):] in ('','world','sworld') and len(text) >= len(player) and
            all(actual in equivalents.get(expected,expected) for actual,expected in zip(text,player)))


def choose(view, player, selected=False, bootstrap=False):
    width, height = view.get('width'), view.get('height')
    if type(width) is not int or type(height) is not int or not 1 <= width*height <= 16*1024**2:
        raise ValueError('无效的菜单观测尺寸')
    rows = []
    for line in view.get('lines', ()):
        text, bounds = line.get('text'), line.get('bounds')
        if not isinstance(text, str) or not isinstance(bounds, list) or len(bounds) != 4:
            raise ValueError('无效的菜单文字观测')
        left, top, right, bottom = bounds
        if not all(isinstance(n, (int,float)) for n in bounds) or not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise ValueError('菜单观测坐标越界')
        # 排除版本/debug HUD；页脚也不是加入目标。
        if top < height*.065 or bottom > height*.94:
            continue
        rows.append((text, compact(text), ((left+right)/2, (top+bottom)/2)))

    def unique(kind, predicate):
        matches = [Action(kind, text, point) for text, normal, point in rows if predicate(normal, text)]
        dedup = []
        for action in matches:
            if not any(abs(action.point[0]-other.point[0])<width*.03 and
                       abs(action.point[1]-other.point[1])<height*.025 for other in dedup):
                dedup.append(action)
        if len(dedup)>1:
            raise ValueError('菜单中有多个相同操作目标，拒绝猜测：'+kind)
        return dedup[0] if dedup else None

    if bootstrap:
        return unique('leave_bootstrap',lambda n,t: n in ('保存并退出','儲存並離開','保存并退岀','save&quit','saveandquit'))
    # 首次欢迎页只选择稍后，不进入登录流程或提交任何账户信息。
    if any(('欢迎来到' in n and '我的世界' in n) or 'welcometominecraft' in n for t,n,p in rows):
        return unique('welcome_later',lambda n,t:n in ('过一会吧','之一会吧','稍后','稍後','maybelater','later'))
    if selected:
        download = unique('download',lambda n,t: n.startswith(('全部下载并加入','downloadall&join','downloadallandjoin','全部下載並加入')))
        if not download:
            download = unique('download',lambda n,t: n.startswith(('下载必要资源包并加入','download&join','downloadandjoin','下載並加入')))
        if download:
            return download
        # 只有已经选中了当前主机卡片，才允许确认首次联机提示。
        if any(any(mark in n for mark in ('线上游戏未分级','onlineplayisnotrated','線上遊戲未分級')) for t,n,p in rows):
            return unique('confirm',lambda n,t: n in ('继续','繼續','continue'))
        return None
    target = unique('host',lambda n,t: host_match(t,player))
    if target:
        # 新版世界卡片的玩家副标题可不接收触控；用同卡片可见的局域网标记
        # 与已确认玩家行之间的图像区域作为点击点，身份仍只由完整玩家名裁决。
        badges = [p for t,n,p in rows if n in ('局域网世界','區域網路世界','lanworld') and
                  abs(p[0]-target.point[0]) < width*.2 and 0 < target.point[1]-p[1] < height*.5]
        if len(badges) == 1:
            return Action(target.kind,target.text,(target.point[0],(target.point[1]+badges[0][1])/2))
        return target
    more = unique('more',lambda n,t: n in ('更多选项','更多選項','moreoptions'))
    if more:
        return more
    return unique('play',lambda n,t: n in ('开始游戏','開始遊戲','play','playgame','开始渫戏','开始戏'))
