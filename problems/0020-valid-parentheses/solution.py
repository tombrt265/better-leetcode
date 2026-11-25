class Solution:
    def isValid(self, s: str) -> bool:
        stack: list[str] = []
        opening_brac: list[str] = ['(', '{', '[']
        closing_brac: list[str] = [')', '}', ']']
        for brac in list(s):
            if brac in opening_brac:
                stack.append(brac)
                continue
            if brac in closing_brac:
                if len(stack) == 0:
                    return False
                if stack[-1] == opening_brac[closing_brac.index(brac)]:
                    stack.pop()
                    continue
                else:
                    return False
        return len(stack) == 0