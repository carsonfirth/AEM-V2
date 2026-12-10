import os

# The names of the subfolders to be created
subfolder_names = ['Finishers', 'Full Moveset', 'Signature Moves', 'Tag Team Moves', 'Submissions', 'Super Finishers', 'Variants']

# The names of the main folders
main_folders = ['men', 'women']

# Iterate over the main folders
for main_folder in main_folders:
    # Check if the main folder exists
    if os.path.exists(main_folder):
        # Get the list of wrestlers' folders in the main folder
        wrestler_folders = os.listdir(main_folder)
        # Iterate over the wrestlers' folders
        for wrestler_folder in wrestler_folders:
            # Construct the path to the wrestler's folder
            wrestler_folder_path = os.path.join(main_folder, wrestler_folder)
            # Check if the wrestler's folder exists
            if os.path.exists(wrestler_folder_path):
                # Iterate over the subfolder names
                for subfolder_name in subfolder_names:
                    # Construct the path to the subfolder
                    subfolder_path = os.path.join(wrestler_folder_path, subfolder_name)
                    # Check if the subfolder exists
                    if not os.path.exists(subfolder_path):
                        # If the subfolder doesn't exist, create it
                        os.makedirs(subfolder_path)