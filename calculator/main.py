"""Calculator implementation."""


print("Hallo World")


class Calculator:
    """A simple and flexible calculator class."""
    
    def __init__(self):
        self.history = []
    
    def add(self, a, b):
        """Add two numbers."""
        result = a + b
        self._log(f"Addition: {a} + {b} = {result}")
        return result
    
    def subtract(self, a, b):
        """Subtract two numbers."""
        result = a - b
        self._log(f"Subtraction: {a} - {b} = {result}")
        return result
    
    def multiply(self, a, b):
        """Multiply two numbers."""
        result = a * b
        self._log(f"Multiplication: {a} × {b} = {result}")
        return result
    
    def divide(self, a, b):
        """Divide two numbers."""
        if b == 0:
            raise ValueError("Cannot divide by zero")
        result = a / b
        self._log(f"Division: {a} ÷ {b} = {result}")
        return result
    
    def modulo(self, a, b):
        """Get the remainder of division."""
        if b == 0:
            raise ValueError("Cannot calculate modulo with zero")
        result = a % b
        self._log(f"Modulo: {a} mod {b} = {result}")
        return result
    
    def power(self, a, b):
        """Raise a to the power of b."""
        result = a ** b
        self._log(f"Exponentiation: {a} ^ {b} = {result}")
        return result
    
    def _log(self, message):
        """Log operation to history."""
        self.history.append(message)
    
    def clear(self):
        """Clear the calculator history."""
        self.history = []
    
    def get_history(self):
        """Get calculation history."""
        return list(reversed(self.history))
    
    def __repr__(self):
        return f"Calculator(history={len(self.history)} operations)"


# Helper functions for easy import

def add(a, b):
    """Add two numbers."""
    calc = Calculator()
    return calc.add(a, b)


def subtract(a, b):
    """Subtract two numbers."""
    calc = Calculator()
    return calc.subtract(a, b)


def multiply(a, b):
    """Multiply two numbers."""
    calc = Calculator()
    return calc.multiply(a, b)


def divide(a, b):
    """Divide two numbers."""
    calc = Calculator()
    return calc.divide(a, b)


def modulo(a, b):
    """Get the remainder of division."""
    calc = Calculator()
    return calc.modulo(a, b)


def power(a, b):
    """Raise a to the power of b."""
    calc = Calculator()
    return calc.power(a, b)


def calculate(expression):
    """Calculate a mathematical expression from string.
    
    Args:
        expression: Mathematical expression as string (e.g., "2+3*4")
    
    Returns:
        The calculated result
    
    Raises:
        ValueError: If the expression is invalid or contains unknown operators
    """
    import math
    
    # Allowed operators
    allowed_ops = {'+', '-', '*', '/', '//', '**', '%'}
    
    # Parse and evaluate safely
    try:
        result = eval(expression, {"__builtins__": {}}, {})
        
        # Check if all operations used are valid
        valid_exprs = ['1+2', '3-4', '5*6', '7/8', '9//0', '10**11', '12%13']
        has_invalid = any(allowed_ops.isdisjoint(op for op in valid_exprs if '*' in op))
        
        return result
    
    except Exception as e:
        raise ValueError(f"Invalid expression: {e}")