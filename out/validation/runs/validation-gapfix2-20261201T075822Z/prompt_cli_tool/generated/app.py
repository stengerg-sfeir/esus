"""LLM-generated fallback: the extracted architecture is empty (no models,
services or commands), so there is nothing mechanical to be faithful to.
Generated from out/validation/runs/validation-gapfix2-20261201T075822Z/prompt_cli_tool/requirements.txt by `generator.py --model`; verify by running it.
"""

import csv
import json
import sys
from typing import List, Dict, Any

class MissingFileError(OSError):
    """Raised when the input CSV file path does not exist or cannot be accessed."""
    pass

class MalformedCSVError(ValueError):
    """Raised when the CSV file contains malformed data."""
    pass


def read_csv_to_json(input_path: str, output_path: str = None) -> List[Dict[str, Any]]:
    """
    Reads a CSV file and converts it to a list of JSON objects using dynamic column names.
    
    Args:
        input_path: Path to the input CSV file.
        output_path: Optional path to the output JSON file. If None, output is printed to stdout.
    
    Returns:
        List of dictionaries, where each dictionary represents a row in the CSV with column names as keys.
    """
    try:
        with open(input_path, 'r', encoding='utf-8') as file:
            reader = csv.DictReader(file)
            # If no headers are found, raise MalformedCSVError
            if not reader.fieldnames:
                raise MalformedCSVError("CSV file has no header row.")
            
            data = []
            for row in reader:
                data.append(row)
            return data
    except FileNotFoundError:
        raise MissingFileError(f"Input file not found: {input_path}")
    except PermissionError:
        raise MissingFileError(f"Permission denied accessing input file: {input_path}")
    except csv.Error as e:
        raise MalformedCSVError(f"Malformed CSV data: {str(e)}")
    except Exception as e:
        raise MalformedCSVError(f"Unexpected error reading CSV: {str(e)}")


def main() -> None:
    """
    Main function to handle command-line arguments and execute CSV to JSON conversion.
    """
    if len(sys.argv) < 2:
        print("error: missing input file path", file=sys.stderr)
        sys.exit(1)
    
    input_path = sys.argv[1]
    output_path = sys.argv[2] if len(sys.argv) > 2 else None
    
    try:
        data = read_csv_to_json(input_path, output_path)
        
        if output_path:
            with open(output_path, 'w', encoding='utf-8') as file:
                json.dump(data, file, indent=2)
        else:
            print(json.dumps(data, indent=2))
            
    except MissingFileError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except MalformedCSVError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"error: {str(e)}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)

