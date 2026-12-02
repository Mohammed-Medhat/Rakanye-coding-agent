# Function to write text repeatedly to console

def write_text(text, count=10):
    """Write the same text to console a specified number of times.
    
    Args:
        text: The text string to write
        count: Number of times to repeat (default: 10)
    
    Returns:
        None - writes directly to stdout
    """
    for i in range(count):
        print(f"Text {i+1}: {text}")

# Example usage
if __name__ == "__main__":
    write_text("hallo wrold")
