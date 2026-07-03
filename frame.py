import utils
import cv2
import math


class Frame:
    matrix = None
    normed = None
    colour = None

    def setMatrix(self, matrix, pos=(0, 0), width=None, height=None):
        self.matrix = matrix
        self.normed = None
        self.colour = None
        self.pos = pos
        self.width = width
        self.height = height

        self.origin = self.pos

    def getNormed(self):
        if self.normed is None:
            self.normed = utils.normaliseImg(self.matrix)

        return self.normed

    def getColour(self):
        if self.colour is None:
            self.colour = cv2.cvtColor(self.matrix, cv2.COLOR_BGRA2BGR)

        return self.colour

    def getPixVal(self, pt, raw=False):
        x = pt[0] - self.origin[0]
        y = pt[1] - self.origin[1]
        crop = self.matrix[y-1:y+1, x-1:x+1]

        if raw:
            return crop

        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        avg = cv2.mean(gray)

        return avg[0]
