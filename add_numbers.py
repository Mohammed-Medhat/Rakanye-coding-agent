# Simple program to add two numbers

def add_two_numbers(num1, num2):
    """Add two numbers and return the result."""
    return num1 + num2

if __name__ == "__main__":
    # Example usage with user input
    try:
        num1 = float(input("Enter first number: "))
        num2 = float(input("Enter second number: "))
        
        result = add_two_numbers(num1, num2)
        print(f"\nResult: {num1} + {num2} = {result}")
    except ValueError:
        print("Invalid input! Please enter numeric values.")
    except EOFError:
        print("No input provided!")

# Alternative usage without input prompts
if __name__ == "__main__":
    a, b = 10, 20  # You can change these numbers as needed
    result = add_two_numbers(a, b)
    print(f"{a} + {b} = {result}")