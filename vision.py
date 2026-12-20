import utils
import constants as cs
import cv2
import numpy as np


class Vision:
    def __init__(self, winCap, message_queue=None, id=None):
        self.winCap = winCap
        self.message_queue = message_queue
        self.rng = np.random.default_rng(seed=6994420)
        self.id = id

        self.claimSprite = utils.loadSprite('claim.png')
        self.storeNowBigSprite = utils.loadSprite('store-now-big.png')
        self.storeNowSmallSprite = utils.loadSprite('store-now-small.png')
        self.sellNowSprite = utils.loadSprite('sell-now.png', shouldNorm=False)
        self.sellNow2Sprite = utils.loadSprite('sell-now-2.png')
        self.fishingButtonSprite = utils.loadSprite('fish-button.png')
        self.brokenRodTitleVi = utils.loadSprite('repair-rod-title-vi.png')
        self.brokenRodTitleEn = utils.loadSprite('repair-rod-title-en.png')
        self.brokenRodTextVi = utils.loadSprite('repair-rod-text-vi.png')
        self.brokenRodTextEn = utils.loadSprite('repair-rod-text-en.png')
        self.openVi = utils.loadSprite('open-vi.png')
        self.openAllVi = utils.loadSprite('open-all-vi.png')
        self.ok = utils.loadSprite('ok.png')
        self.yes = utils.loadSprite('yes.png')
        self.confirm = utils.loadSprite('xac-nhan.png')
        self.fullBag = utils.loadSprite('full-bag.png')
        self.cantFishForTheDay = utils.loadSprite('cant-fish-for-the-day.png')
        self.mutantSymbol = utils.loadSprite('mutant-symbol.png')

        self.clickHere1 = utils.loadSprite('click-here-1.png')
        self.clickHere2 = utils.loadSprite('click-here-2.png')
        self.clickHere3 = utils.loadSprite('click-here-3.png')
        self.clickHere4 = utils.loadSprite('click-here-4.png')

        self.mine = utils.loadSprite('mine.png')
        self.gottaAimAndHit = utils.loadSprite('gotta-aim-and-hit.png')
        self.hitMissing = utils.loadSprite('hit-missing.png')
        self.hitTheVoid = utils.loadSprite('hit-the-void.png')

    def log(self, message):
        """Log message to both console and GUI if message_queue is available"""
        print(message)
        if self.message_queue:
            self.message_queue.put(f"{message}\n")

    def seeBrokenRod(self, frame):
        detectedVi = [utils.detectSprite(frame.getNormed(), sprite, r=self.winCap.ratio) for sprite in [
            self.brokenRodTitleVi, self.brokenRodTextVi]]
        detectedEn = [utils.detectSprite(frame.getNormed(), sprite, r=self.winCap.ratio) for sprite in [
            self.brokenRodTitleEn, self.brokenRodTextEn]]

        return all(match >= 0.7 for (match, _, _) in detectedVi) or all(match >= 0.7 for (match, _, _) in detectedEn)

    def seeFishingButton(self, frame):
        fishingDetected = utils.detectSprite(
            frame.getNormed(), self.fishingButtonSprite, r=self.winCap.ratio)

        return fishingDetected[0] >= 0.7

    def seeSellNowButton(self, frame):
        sellNow2Detected = utils.detectSprite(
            frame.getNormed(), self.sellNow2Sprite, r=self.winCap.ratio)

        if sellNow2Detected[0] >= 0.7:
            return True, sellNow2Detected[1], sellNow2Detected[2]

        sellNowDetected = utils.detectSprite(
            frame.getColour(), self.sellNowSprite, r=self.winCap.ratio)

        return sellNowDetected[0] >= 0.7, sellNowDetected[1], sellNowDetected[2]

    def seeStoreButton(self, frame):
        storeNowBigDetected = utils.detectSprite(
            frame.getNormed(), self.storeNowBigSprite, r=self.winCap.ratio)
        storeNowSmallDetected = utils.detectSprite(
            frame.getNormed(), self.storeNowSmallSprite, r=self.winCap.ratio)

        self.log(f'{self.id} storeNowBigDetected: {storeNowBigDetected}')
        if storeNowBigDetected[0] >= 0.7:
            return storeNowBigDetected

        self.log(f'{self.id} storeDetected: {storeNowSmallDetected}')

        if storeNowSmallDetected[0] >= 0.7:
            return storeNowSmallDetected

        return False, None, None

    def seeCardsToOpen(self, frame):
        openDetected = utils.detectSprite(
            frame.getNormed(), self.openVi, r=self.winCap.ratio)

        # self.log(f'openDetected: {openDetected}')

        return openDetected[0] >= 0.83, openDetected[1], openDetected[2]

    def seeOpenAll(self, frame):
        openAllDetected = utils.detectSprite(
            frame.getNormed(), self.openAllVi, r=self.winCap.ratio)

        # self.log(f'openAllDetected: {openAllDetected}')

        return openAllDetected[0] >= 0.7, openAllDetected[1], openAllDetected[2]

    def seeOk(self, frame):
        okDetected = utils.detectSprite(
            frame.getNormed(), self.ok, r=self.winCap.ratio)

        self.log(f'okDetected: {okDetected}')

        return okDetected[0] >= 0.9, okDetected[1], okDetected[2]

    def seeBunchOfClickHere(self, frame):
        detectedClickHere = [utils.detectSprite(frame.getNormed(), sprite, r=self.winCap.ratio) for sprite in [
            self.clickHere1, self.clickHere2, self.clickHere3, self.clickHere4]]

        # self.log(f'detectedClickHere: {detectedClickHere}')

        for (match, start, end) in detectedClickHere:
            if match >= 0.7:
                return True, start, end

        return False, None, None

    def seeYes(self, frame):
        confirmDetected = utils.detectSprite(
            frame.getNormed(), self.confirm, r=self.winCap.ratio)

        if confirmDetected[0] >= 0.7:
            return confirmDetected

        yesDetected = utils.detectSprite(
            frame.getNormed(), self.yes, r=self.winCap.ratio)

        self.log(f'yesDetected: {yesDetected}')

        return yesDetected[0] >= 0.85, yesDetected[1], yesDetected[2]

    def seeFullBagOrCantFish(self, frame):
        fullBagDetected = utils.detectSprite(
            frame.getNormed(), self.fullBag, r=self.winCap.ratio)
        cantFishDetected = utils.detectSprite(
            frame.getNormed(), self.cantFishForTheDay, r=self.winCap.ratio)

        if cantFishDetected[0] >= 0.7:
            return cantFishDetected[0] >= 0.7, cantFishDetected[1], cantFishDetected[2]

        # self.log(f'fullBagDetected: {fullBagDetected}')

        return fullBagDetected[0] >= 0.7, fullBagDetected[1], fullBagDetected[2]

    def seeMine(self, frame):
        mineDetected = utils.detectSprite(
            frame.getNormed(), self.mine, r=self.winCap.ratio)

        # self.log(f'mineDetected: {mineDetected}')

        return mineDetected[0] >= 0.55, mineDetected[1], mineDetected[2]

    def seeCannotMine(self, frame):
        cantHitDtected = [utils.detectSprite(frame.getNormed(), sprite, r=self.winCap.ratio) for sprite in [
            self.hitMissing, self.hitTheVoid, self.gottaAimAndHit]]

        # detected_values = list(
        #     map(lambda detected: detected[0], cantHitDtected))
        # if self.message_queue:
        #     self.message_queue.put(
        #         f"Cant Hit Detection values: {detected_values}\n")
        # else:
        #     print(f"Cant Hit Detection values: {detected_values}")

        for (match, start, end) in cantHitDtected:
            if match >= 0.7:
                return True, start, end

        return False, None, None

    def seeCatchCard(self, frame):
        """The card showing what we caught: (kind, colour) or None. Expects the 960x540 game picture.

        kind is 'fish' (has a size) or 'item' (junk, card packs). The colour is the one most of the
        circle's rim has, so the fish covering part of it or a slightly different shade doesn't matter.
        """
        img = frame.getColour().astype(int)
        if (img[40:490, 600:940].min(2) > 245).mean() < .3:
            return None
        ys, xs = np.mgrid[0:540, 0:960]
        best = None
        for kind, cy, r in (('fish', 155, 47), ('item', 193, 61)):
            dist = np.hypot(xs - 770, ys - cy)
            rim = img[(dist > r * .80) & (dist < r * .94)]
            around = img[(dist > r * 1.08) & (dist < r * 1.16)]
            edge = (around.min(1) > 240).mean() - (rim.min(1) > 240).mean()
            for name, bgr in cs.CARD_COLOURS.items():
                score = (np.abs(rim - bgr).max(1) < 14).mean() * edge
                if best is None or score > best[0]:
                    best = (score, kind, name)
        return best[1], best[2] if best[0] > .2 else None

    def captureAndGetFishColour(self):
        """What we caught: (frame, colour from memory, colour of the card). None where it isn't a known fish."""
        frame = self.winCap.capture()
        card = self.seeCatchCard(frame)
        seen = card[1] if card and card[0] == 'fish' else None
        itemId, size, known = self.winCap.getCaughtFish()
        self.log(f'caught: id {itemId}, {size} cm, memory: {known}, card: {card}')
        return frame, known, seen
